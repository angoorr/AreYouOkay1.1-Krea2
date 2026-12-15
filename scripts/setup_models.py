"""Concurrent, byte-resumable installation. All transfer state stays outside models/."""
import asyncio
import contextlib
from collections import deque
import hashlib
import ipaddress
from aiohttp.resolver import ThreadedResolver
import json
import os
from pathlib import Path
import random
import re
import time
from urllib.parse import quote, unquote, urljoin, urlsplit

import aiohttp

import direct_stage

MANIFEST = Path("/usr/local/share/runpod/assets.lock.json")

WINDOW = 25
RATE = 50_000_000
INTERVAL = 5
RETRIES = 9
CHUNK = 256 * 1024
DIRECT_STAGE_MIN = 4_000_000_000

class PublicResolver(ThreadedResolver):
    async def resolve(self, host, port=0, family=0):
        addresses = await super().resolve(host, port, family)
        if not addresses or any(not ipaddress.ip_address(a["host"]).is_global for a in addresses):
            raise OSError("Non-public download destination")
        return addresses


def check_url(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise InstallIssue("Expected an HTTPS download URL without user information")
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        if "." not in parsed.hostname:
            raise InstallIssue("Expected a public download host") from None
    else:
        if not address.is_global:
            raise InstallIssue("Non-public download destination")


def pieces(n):
    return 1 + (n > 400_000_000) + (n > 1_000_000_000) + (n > 8_000_000_000)

def log(msg):
    print(msg, flush=True)

class CivitaiUnauthorized(OSError):
    """The Civitai download origin rejected this credential."""

def headers_for(url):
    host = urlsplit(url).netloc
    key = {'huggingface.co':'HF_TOKEN','civitai.com':'CIVITAI_TOKEN','civitai.red':'CIVITAI_TOKEN'}.get(host)
    token = os.environ.get(key, '').strip() if key else ''
    return {'Authorization':'Bearer '+token} if token else {}

@contextlib.asynccontextmanager
async def response(client, url, start, end, validator=None):
    origin = urlsplit(url).netloc
    for _ in range(9):
        if isinstance(getattr(getattr(client, "connector", None), "_resolver", None), PublicResolver):
            check_url(url)
        if urlsplit(url).scheme != 'https' and not (client is not None and urlsplit(url).hostname=='127.0.0.1'):
            raise ValueError('HTTPS source required')
        async with client.get(url,headers={**(headers_for(url) if urlsplit(url).netloc == origin else {}),**({'If-Range':validator} if validator else {}),'Range':f'bytes={start}-{end}','Accept-Encoding':'identity'},allow_redirects=False) as r:
            if r.status in (301,302,303,307,308):
                url=urljoin(url,r.headers['Location'])
                continue
            if r.status in (429,503):
                delay=r.headers.get('Retry-After','1')
                await asyncio.sleep(min(30,int(delay)) if delay.isdigit() else 2)
            if r.status==401 and urlsplit(url).netloc in ('civitai.com','civitai.red'):
                raise CivitaiUnauthorized('HTTP 401: check CIVITAI_TOKEN secret binding and access to the requested file ID')
            if r.status!=206 or r.headers.get('Content-Encoding','identity')!='identity':
                raise OSError(f'expected identity-encoded HTTP 206, received {r.status}')
            yield r
            return
    raise OSError('redirect limit')

class InstallIssue(ValueError):
    """Operator-facing message containing no credentials or request URLs."""


async def character(client):
    url=os.getenv('CHARACTER_LORA_URL','').strip()
    if not url:return
    try:
        u=urlsplit(url)
    except ValueError:
        raise InstallIssue('CHARACTER_LORA_URL must be a valid HTTPS file URL') from None
    name=os.getenv('CHARACTER_LORA_FILENAME') or unquote(u.path.rsplit('/',1)[-1])
    if not re.fullmatch(r'[\w-][\w .-]{0,180}\.safetensors',name) or u.scheme!='https' or u.username or u.password:
        raise InstallIssue('Check CHARACTER_LORA_URL (plain HTTPS URL) and CHARACTER_LORA_FILENAME (plain .safetensors basename, or unset)')
    digest=os.getenv('CHARACTER_LORA_SHA256','').lower()
    size=None
    if u.netloc=='huggingface.co':
        m=re.fullmatch(r'/([^/]+/[^/]+)/(?:resolve|blob)/([^/]+)/(.+)',u.path)
        if not m:raise InstallIssue('Use an HF file URL containing /resolve/REVISION/filename.safetensors')
        repo,rev,path=m.groups()
        token=os.environ.get('HF_TOKEN','').strip()
        if token.startswith('{{'):
            raise InstallIssue('HF_TOKEN is an unresolved RunPod secret reference')
        # Read identity directly from the file endpoint when available. This also
        # avoids requiring a repository-wide listing for a private file.
        direct=f'https://huggingface.co/{repo}/resolve/{rev}/{path}'
        commit=actual=None
        async with client.head(direct,headers=headers_for(direct),allow_redirects=False) as r:
            if r.status in (200,301,302,303,307,308):
                commit=r.headers.get('X-Repo-Commit','')
                actual=r.headers.get('X-Linked-Etag','').strip('"').lower()
                total=r.headers.get('X-Linked-Size','')
                size=int(total) if total.isdecimal() else None
        if not (commit and re.fullmatch('[a-f0-9]{40}',commit) and actual and re.fullmatch('[a-f0-9]{64}',actual) and size):
            api='https://huggingface.co/api/models/'+repo+'/revision/'+rev+'?blobs=true'
            async with client.get(api,headers=headers_for(api),auto_decompress=True,allow_redirects=False) as r:
                if r.status!=200:
                    hint='check the repo, revision and HF_TOKEN read permission' if r.status in (401,403,404) else 'check HF availability and the repository revision'
                    raise InstallIssue(f'Character identity lookup HTTP {r.status}: {hint}')
                data=await r.json()
            entry=next((f for f in data.get('siblings',[]) if f.get('rfilename')==unquote(path)),None)
            if not entry:raise InstallIssue('Character file path was not found at the requested HF revision')
            actual=(entry.get('lfs') or {}).get('sha256','')
            commit=data.get('sha','');size=entry.get('size')
            if not (re.fullmatch('[a-f0-9]{40}',commit) and re.fullmatch('[a-f0-9]{64}',actual) and isinstance(size,int) and size>0):
                raise InstallIssue('HF metadata did not provide the commit, file size and LFS SHA-256 needed for verification')
        if digest and digest!=actual:raise InstallIssue('CHARACTER_LORA_SHA256 conflicts with the HF file digest')
        digest=actual
        url=f"https://huggingface.co/{repo}/resolve/{commit}/{path}"
    if not re.fullmatch('[a-f0-9]{64}',digest):raise InstallIssue('A non-HF URL needs CHARACTER_LORA_SHA256; for HF use a huggingface.co file URL')
    folder = 'loras/character/'
    return dict(destination=folder+name,bytes=size,sha256=digest,urls=[url])

def sync_piece(target):
    with target.open('r+b') as written:
        os.fsync(written.fileno())


async def move_piece(client, a, target, start, end, index, sources, offsets, checkpoint=None):
    if checkpoint is None:
        received = target.stat().st_size if target.exists() else 0
    else:
        received = direct_stage.read_cursor(checkpoint, end-start+1)
    durable = received
    if received>end-start+1:raise ValueError('Oversize retained piece')
    offsets[index]=received
    for attempt in range(RETRIES):
        source = sources[attempt % len(sources)]
        if start+received>end:return
        cursor=start+received
        try:
            async with response(client,source,cursor,end,a.get('_etags',{}).get(source)) as r:
                tag=a.get("_etags",{}).get(source)
                if tag and r.headers.get("ETag")!=tag:raise OSError("source validator changed")
                expected=f"bytes {cursor}-{end}/{a['bytes']}"
                if r.headers.get('Content-Range')!=expected:raise OSError('Content-Range mismatch')
                interval=min(1.0, WINDOW/4)
                history=deque([(time.monotonic(),received)])
                tick=history[0][0]+interval
                with target.open("r+b" if checkpoint else "ab",buffering=0) as out:
                    while start+received<=end:
                        length=min(CHUNK,end-start-received+1)
                        read=asyncio.create_task(r.content.read(length))
                        try:
                            while True:
                                done,_=await asyncio.wait([read],timeout=max(0,tick-time.monotonic()))
                                if done:
                                    block=read.result()
                                    if not block:raise OSError('early EOF')
                                    if checkpoint:
                                        direct_stage.write_at(out, start+received, block)
                                        n = len(block)
                                    else:
                                        n = out.write(block)
                                    received += n
                                    offsets[index] = received
                                    if n!=len(block):raise OSError('short write')
                                    if checkpoint and received-durable >= direct_stage.CHECKPOINT_BYTES:
                                        await direct_stage.finish_disk_operation(
                                            direct_stage.checkpoint_range, target, checkpoint, received)
                                        durable = received
                                now=time.monotonic()
                                if now>=tick:
                                    history.append((now,received))
                                    while len(history)>1 and history[1][0]<=now-WINDOW:
                                        history.popleft()
                                    then,prior=history[0]
                                    elapsed = now - then
                                    if start + received <= end and elapsed >= WINDOW:
                                        speed = (received - prior) / elapsed
                                        remaining = sum(
                                            position < a["bytes"]*(i+1)//len(offsets) - a["bytes"]*i//len(offsets)
                                            for i, position in enumerate(offsets)
                                        )
                                        target_rate = RATE / max(1, remaining)
                                        if speed < target_rate:
                                            raise TimeoutError(f"slow over {elapsed:.1f}s, {speed/1e6:.1f} MB/s below {target_rate/1e6:.1f} MB/s minimum")
                                    tick=now+interval
                                if done:break
                        finally:
                            if not read.done():
                                read.cancel()
                                with contextlib.suppress(asyncio.CancelledError):await read
        except (OSError,aiohttp.ClientError,TimeoutError) as exc:
            if checkpoint and received > durable:
                await direct_stage.finish_disk_operation(
                    direct_stage.checkpoint_range, target, checkpoint, received)
                durable = received
            reason = str(exc) if isinstance(exc, TimeoutError) and str(exc).startswith("slow over ") else type(exc).__name__
            next_host = urlsplit(sources[(attempt+1) % len(sources)]).hostname
            log(f"{Path(a['destination']).name} piece {index+1} reconnect at {start+received} via {next_host} ({reason}); retaining bytes")
            if attempt+1<RETRIES:await asyncio.sleep(min(5,attempt)+random.random()/4)
        else:
            if checkpoint:
                if received > durable:
                    await direct_stage.finish_disk_operation(
                        direct_stage.checkpoint_range, target, checkpoint, received)
            else:
                await asyncio.to_thread(sync_piece, target)
            return
    raise RuntimeError('Range retry limit; supply a same-SHA-256 range-capable mirror for '+a['destination'])

def verify(path,a,digest=None):
    if not path.is_file() or path.stat().st_size!=a['bytes']:return False
    if digest is None:
        with path.open('rb') as f:
            digest = hashlib.file_digest(f,'sha256').hexdigest()
    if digest != a['sha256']:return False
    if not a['destination'].lower().endswith('.safetensors'):return True
    from safetensors import safe_open
    with safe_open(str(path),framework='np') as f:return bool(f.keys())

async def install(client,a,root):
    import fcntl
    dest=root/'models'/a['destination']
    dest.parent.mkdir(parents=True,exist_ok=True)
    lockdir=root/'.model-staging'/hashlib.sha256(a['destination'].encode()).hexdigest()
    lockdir.mkdir(parents=True,exist_ok=True)
    with (lockdir/'install.lock').open('ab') as lock:
        await asyncio.to_thread(fcntl.flock,lock,fcntl.LOCK_EX)
        await locked(client,a,dest,lockdir)

async def locked(client,a,dest,lockdir):
    tic=time.monotonic()
    offsets=[]
    size=a.get('bytes')
    phase = 'checking cached file and sources'
    assembled_bytes = 0
    async def report():
        prev=0;last=tic
        while True:
            await asyncio.sleep(INTERVAL)
            now=time.monotonic();cur=sum(offsets)
            total=f'{size/1e6:.1f}' if size else '?'
            speed = max(0, cur - prev) / (now - last) / 1e6
            progress = f'{dest.name}: {cur/1e6:.1f}/{total} MB, {speed:.1f} MB/s'
            if phase in ('assembling and hashing', 'hashing staged file'):
                log(f'{progress} | {phase} {assembled_bytes/1e6:.1f}/{total} MB')
            elif phase != 'downloading':
                log(f'{progress} | {phase}')
            else:
                log(progress)
            prev=cur;last=now
    monitor=asyncio.create_task(report())
    try:
        if size and await asyncio.to_thread(verify,dest,a):
            log('Cached and verified '+dest.name);return
        sources=[]
        primary_token = a.get('primary_token')
        for index, url in enumerate(a['urls']):
            if index == 0 and primary_token and not os.getenv(primary_token, '').strip():
                log(f'{dest.name}: set {primary_token} to enable the primary source; checking any verified alternates')
                continue
            try:
                offset=1 if primary_token or a.get('range_check')=='requires_pod_auth' else 0
                async with response(client,url,offset,offset) as r:
                    m=re.fullmatch(rf'bytes {offset}-{offset}/(\d+)',r.headers.get('Content-Range',''))
                    if not m or (size and int(m[1])!=size) or await r.content.readexactly(1)==b'':continue
                    size=int(m[1]);sources.append(url)
                    tag=r.headers.get('ETag','')
                    if tag.startswith('"') and tag.endswith('"'):
                        a.setdefault('_etags',{})[url]=tag
            except (OSError,aiohttp.ClientError,asyncio.IncompleteReadError) as e:
                reason=str(e) if type(e) in (OSError,CivitaiUnauthorized) else type(e).__name__
                log(f'{dest.name}: range probe at {urlsplit(url).hostname} failed ({reason})')
                continue
        if not sources:raise RuntimeError('No compatible range source for '+dest.name+'; provide a direct same-hash mirror')
        discovered_size = not a.get('bytes')
        a['bytes']=size
        if discovered_size and await asyncio.to_thread(verify,dest,a):
            log('Cached and verified '+dest.name);return
        count=pieces(size)
        if a.get('id') == 'vae' and 64 * 1024**2 <= size <= 400_000_000:
            count = 3
        limit=os.getenv('MODEL_STREAMS_PER_LARGE_FILE')
        if limit:
            if limit not in ('1','2','3','4'):raise InstallIssue('MODEL_STREAMS_PER_LARGE_FILE must be 1 through 4')
            count=min(count,max(2 if size > 400_000_000 else 1,int(limit)))
        offsets.extend([0]*count)
        phase = 'downloading'
        log(f'Start {dest.name}: {size} bytes, {count} pieces from {urlsplit(sources[0]).hostname}')
        stage=lockdir/(a['sha256']+'-'+str(size)+'-'+str(count))
        stage.mkdir(exist_ok=True)
        parts=[stage/f'piece-{i}' for i in range(count)]
        stage_mode = os.getenv("MODEL_MULTIPART_STAGE", "direct") or "direct"
        if stage_mode not in ("direct", "pieces"):
            raise InstallIssue("MODEL_MULTIPART_STAGE must be direct or pieces")
        use_direct = (count > 1 and size >= DIRECT_STAGE_MIN and stage_mode == "direct"
                      and not any(piece.exists() for piece in parts))
        if use_direct:
            partial = stage / "direct-stage" / "payload"
            partial.parent.mkdir(exist_ok=True)
            for directory in (lockdir.parent.parent, lockdir.parent, lockdir, stage):
                direct_stage.sync_directory(directory)
            await direct_stage.finish_disk_operation(direct_stage.prepare, partial, size)
            cursors = [partial.parent/f"range-{i}.cursor" for i in range(count)]
            log(f"{dest.name}: writing disjoint ranges into one staging file")
        else:
            cursors = [None]*count
        jobs = [move_piece(client, a, partial if use_direct else part, size*i//count,
                           size*(i+1)//count-1, i, sources, offsets, cursors[i])
                for i, part in enumerate(parts)]
        statuses=await asyncio.gather(*jobs,return_exceptions=True)
        errors=[s for s in statuses if isinstance(s,Exception)]
        if errors:raise ExceptionGroup("Incomplete pieces",errors)
        network_elapsed = time.monotonic() - tic
        if use_direct:
            for i, cursor in enumerate(cursors):
                length = size*(i+1)//count - size*i//count
                if direct_stage.read_cursor(cursor, length) != length:
                    raise InstallIssue("Direct-stage range is missing a complete durable cursor")
            phase = "hashing staged file"
        else:
            phase = 'assembling and hashing' if count > 1 else 'verifying SHA-256 and file format'
        log(f'{dest.name}: all {size/1e6:.1f} MB received; {phase}')

        def publish():
            nonlocal assembled_bytes
            candidate = parts[0]
            digest = None
            if use_direct:
                candidate = partial
                hash_started = time.monotonic()
                with partial.open("rb") as file:
                    hash_state = hashlib.sha256()
                    while block := file.read(4 * 1024**2):
                        hash_state.update(block)
                        assembled_bytes += len(block)
                    digest = hash_state.hexdigest()
                log(f"{dest.name}: staged SHA-256 pass took {time.monotonic()-hash_started:.1f}s")
            elif count > 1:
                hash_state = hashlib.sha256()
                candidate = stage / 'assembled'
                with candidate.open('wb') as out:
                    for piece in parts:
                        with piece.open('rb') as src:
                            while block := src.read(4 * 1024**2):
                                if out.write(block) != len(block):
                                    raise OSError('Short assembly write')
                                hash_state.update(block)
                                assembled_bytes += len(block)
                    out.flush()
                    os.fsync(out.fileno())
                digest = hash_state.hexdigest()
            publish_started = time.monotonic()
            if not verify(candidate,a,digest):
                log(f'{dest.name}: SHA-256, length or Safetensors validation failed; preserving staged version')
                raise ValueError('Integrity failed; retained pieces for '+dest.name)
            os.replace(candidate,dest)
            if use_direct:
                direct_stage.sync_directory(dest.parent)
                for cursor in cursors:
                    cursor.unlink(missing_ok=True)
                direct_stage.sync_directory(partial.parent)
                log(f"{dest.name}: format validation and publication took {time.monotonic()-publish_started:.1f}s")
            else:
                for part in parts:
                    part.unlink(missing_ok=True)
        await direct_stage.finish_disk_operation(publish)
        log(f'Installed and verified {dest.name} (transfer {network_elapsed:.1f}s, finalization {time.monotonic()-tic-network_elapsed:.1f}s)')
    finally:
        monitor.cancel()
        with contextlib.suppress(asyncio.CancelledError):await monitor

def setting(name, default, maximum):
    value = os.getenv(name, str(default))
    if not value.isascii() or not value.isdecimal() or len(value) > 8 or not 1 <= int(value) <= maximum:
        raise InstallIssue(f"{name} must be a whole number from 1 to {maximum}")
    return int(value)


def enabled_assets(assets, env):
    return [a for a in assets if (not a.get("requires_token") or env.get(a["requires_token"], "").strip())
            and (not a.get("enable_env") or env.get(a["enable_env"], "").strip() == "1")]


async def main():
    root = Path(os.environ["COMFYUI_ROOT"])
    manifest = json.loads(MANIFEST.read_text())
    assets = enabled_assets(manifest, os.environ)
    fixed = {asset["destination"]: asset["sha256"] for asset in assets}
    for asset in manifest:
        if asset not in assets:
            log(f"Skipped {Path(asset['destination']).name}: {(asset.get('requires_token') or asset['enable_env'])} is unset or disabled")
    if not os.getenv("CHARACTER_LORA_URL","").strip():
        log("Skipped optional character LoRA: CHARACTER_LORA_URL is unset")
    for asset in assets:
        for url in asset["urls"]:
            check_url(url)
    enabled = bool(os.getenv("CHARACTER_LORA_URL","").strip())
    if enabled:
        check_url(os.environ["CHARACTER_LORA_URL"].strip())
    count = len(assets)+int(enabled)
    workers = setting("MODEL_DOWNLOAD_WORKERS",max(1,count),32)
    maximum = setting("MODEL_MAX_CONNECTIONS",32,64)
    per_origin = setting("MODEL_MAX_CONNECTIONS_PER_ORIGIN",maximum,maximum)
    timeout = setting("MODEL_TRANSFER_TIMEOUT",3600,86400)
    slots = asyncio.Semaphore(workers)
    resolver = PublicResolver()
    connector = aiohttp.TCPConnector(limit=maximum,limit_per_host=per_origin,resolver=resolver,force_close=True)
    async with aiohttp.ClientSession(connector=connector, cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=None,sock_connect=10,sock_read=15),auto_decompress=False) as client:
        async def task(asset):
            label = asset["destination"] if asset else "character"
            try:
                async with slots:
                    row = asset if asset else await character(client)
                    if asset is None and row["destination"] in fixed:
                        if row["sha256"] != fixed[row["destination"]]:
                            raise InstallIssue("The optional character conflicts with a fixed model filename. Use CHARACTER_LORA_FILENAME to give the optional character a unique name")
                        log(f"{Path(row['destination']).name}: already scheduled as a fixed model")
                    else:
                        await install(client,row,root)
                    if asset is None:
                        state = root/".model-staging/character-selection.json"
                        temporary = state.with_suffix(".tmp")
                        temporary.write_text(json.dumps(row["destination"]))
                        temporary.replace(state)
                return True
            except Exception as exc:
                reason = str(exc) if isinstance(exc,InstallIssue) else type(exc).__name__
                log(f"FAILED {label}: {reason}. See preceding transfer diagnostics.")
                return False
        log(f"Enabled files: {count}; workers: {workers}; sockets: {maximum} total, {per_origin} per host")
        async with asyncio.timeout(timeout):
            results = await asyncio.gather(*(task(row) for row in assets), *([task(None)] if enabled else []))
        if not all(results):
            raise SystemExit("Model installation incomplete")
    log("All configured weights verified")


if __name__=="__main__":
    try:
        asyncio.run(main())
    except InstallIssue as exc:
        raise SystemExit(str(exc)) from None
    except TimeoutError:
        raise SystemExit("Installer transfer deadline reached. Partial ranges retained.") from None
