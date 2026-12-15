"""Deterministic local HTTP fixtures. No GPU, credentials or external downloads."""
import asyncio
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from aiohttp import web, ClientSession
import setup_models as m

class Transfers(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        header=b'{"x":{"dtype":"U8","shape":[200000],"data_offsets":[0,200000]}}'
        self.raw=struct.pack('<Q',len(header))+header+bytes(200000)
        self.log=[]
        self.actions=[]
        self.slow_fixture_active=False
        self.staged_prefix=None
        async def serve(req):
            start,end=map(int,req.headers['Range'][6:].split('-'))
            self.log.append((req.path,start,end))
            mode=self.actions.pop(0) if end and self.actions else 'ok'
            if req.path=='/bad' or mode=='reject':return web.Response(body=b'no')
            data=self.raw[start:end+1]
            headers={'Content-Range':f'bytes {start}-{end}/{len(self.raw)}'}
            if mode=='changed':data=b'x'*len(data)
            if mode=='wrong':headers['Content-Range']='bytes 0-1/2'
            if self.slow_fixture_active and req.path=='/b' and end>start:
                (piece,) = self.stage.glob('*/piece-0')
                self.staged_prefix=piece.read_bytes()
            if mode=='below50':
                self.slow_fixture_active=True
                r=web.StreamResponse(status=206,headers=headers)
                await r.prepare(req)
                try:
                    for offset in range(0,len(data)//2,40_000):
                        await r.write(data[offset:offset+40_000])
                        await asyncio.sleep(.02)
                    await asyncio.sleep(1)
                except ConnectionError:
                    pass
                return r
            if mode=='slow25':
                r=web.StreamResponse(status=206,headers=headers);await r.prepare(req)
                try:
                    for i in range(30):
                        await r.write(data[i:i+1]);await asyncio.sleep(1)
                except ConnectionError:pass
                return r
            if mode=='silent':
                r=web.StreamResponse(status=206,headers=headers);await r.prepare(req);await asyncio.sleep(.35);return r
            if mode in ('stall','cut'):
                r=web.StreamResponse(status=206,headers=headers);await r.prepare(req)
                await r.write(data[:1300])
                if mode=='stall':await asyncio.sleep(.27)
                return r
            return web.Response(status=206,headers=headers,body=data)
        app=web.Application();app.router.add_get('/{name}',serve)
        self.server=web.AppRunner(app);await self.server.setup()
        site=web.TCPSite(self.server,'127.0.0.1',0);await site.start()
        self.url='http://127.0.0.1:'+str(site._server.sockets[0].getsockname()[1])
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.stage=self.root/'staging';self.stage.mkdir()
        self.dest=self.root/'small.safetensors'
        self.asset=dict(destination='odd/small.safetensors',urls=[self.url+'/a',self.url+'/b'],bytes=len(self.raw),sha256=hashlib.sha256(self.raw).hexdigest())
        self.client=ClientSession()
    async def asyncTearDown(self):
        await self.client.close();await self.server.cleanup();self.tmp.cleanup()
    async def run_transfer(self):
        await m.locked(self.client,self.asset,self.dest,self.stage)
    async def test_main_installs_private_character_alongside_fixed_lora(self):
        base = "https://huggingface.co/fixture/private/resolve/"
        name = "extra-character.safetensors"
        revision = "a"*40
        private = base+revision+"/"+name
        fixed_name = "loras/lenovo_krea2.safetensors"
        fixed_url = "https://huggingface.co/fixture/fixed/resolve/"+revision+"/lenovo_krea2.safetensors"
        cdn = "https://fixture-cdn.example/a"
        digest = self.asset["sha256"]
        seen = []
        case = self

        class Hub:
            @contextlib.asynccontextmanager
            async def head(self,url,**kw):
                case.assertEqual(url,base+"main/"+name)
                case.assertEqual(kw["headers"]["Authorization"],"Bearer fixture-hf-token")
                case.assertFalse(kw["allow_redirects"])
                yield SimpleNamespace(status=302,headers={
                    "X-Repo-Commit":revision, "X-Linked-Etag":digest, "X-Linked-Size":str(len(case.raw))})

            @contextlib.asynccontextmanager
            async def get(self,url,**kw):
                seen.append(url)
                if url in (private,fixed_url):
                    case.assertEqual(kw["headers"]["Authorization"],"Bearer fixture-hf-token")
                    yield SimpleNamespace(status=302,headers={"Location":cdn})
                else:
                    case.assertEqual(url,cdn)
                    case.assertNotIn("Authorization",kw["headers"])
                    async with case.client.get(case.url+"/a",**kw) as response:
                        yield response

        @contextlib.asynccontextmanager
        async def session(**kw):
            try:
                yield Hub()
            finally:
                await kw["connector"].close()

        manifest = self.root/"assets.json"
        manifest.write_text(json.dumps([{**self.asset, "destination":fixed_name,"urls":[fixed_url]}]))
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ,{
                "COMFYUI_ROOT":str(self.root),"HF_TOKEN":"fixture-hf-token","CHARACTER_LORA_URL":base+"main/"+name
            },clear=True))
            stack.enter_context(patch.object(m,"MANIFEST",manifest))
            stack.enter_context(patch.object(m.aiohttp,"ClientSession",session))
            if os.name == "nt":
                stack.enter_context(patch.dict(sys.modules,{"fcntl":SimpleNamespace(flock=lambda *_:None, LOCK_EX=1)}))
            await m.main()
        character = "loras/character/"+name
        for destination in (fixed_name,character):
            self.assertEqual((self.root/"models"/destination).read_bytes(),self.raw)
        self.assertEqual(json.loads((self.root/".model-staging/character-selection.json").read_text()),character)
        self.assertIn(private,seen)
        self.assertIn(fixed_url,seen)

    async def test_deferred_probe_before_publication(self):
        self.asset['range_check']='requires_pod_auth'
        self.actions=['reject','reject']
        with self.assertRaises(RuntimeError):await self.run_transfer()
        self.assertFalse(self.dest.exists())
        self.assertTrue(all((s,e)==(1,1) for _,s,e in self.log))
        await self.run_transfer()
        self.assertEqual(self.dest.read_bytes(),self.raw)
    async def test_preferred_source_requires_token(self):
        self.asset["primary_token"] = "CIVITAI_TOKEN"
        with patch.dict(os.environ, {"CIVITAI_TOKEN": ""}):
            await self.run_transfer()
        self.assertEqual([path for path, _, _ in self.log], ["/b", "/b"])
        self.dest.unlink()
        self.log.clear()
        with patch.dict(os.environ, {"CIVITAI_TOKEN": "fixture"}):
            await self.run_transfer()
        self.assertEqual(self.log[:2], [("/a", 1, 1), ("/b", 1, 1)])
        self.assertEqual(self.log[2][0], "/a")
        self.assertEqual(self.dest.read_bytes(), self.raw)

    async def test_stall_and_alternate(self):
        self.actions=['stall']
        out=io.StringIO()
        with patch.object(m,'WINDOW',.12),patch.object(m,'INTERVAL',.035),contextlib.redirect_stdout(out):await self.run_transfer()
        self.assertIn('0.0 MB/s',out.getvalue())
        self.assertEqual([(u,s) for u,s,e in self.log if e],[('/a',0),('/b',1300)])
        self.assertEqual(self.dest.read_bytes(),self.raw)
    async def test_two_jobs_and_zero_byte_stall(self):
        self.actions=['silent']
        other={**self.asset,'destination':'other/healthy.safetensors'}
        separate=self.root/'second';separate.mkdir()
        out=io.StringIO()
        with patch.object(m,'WINDOW',.16),patch.object(m,'INTERVAL',.035),contextlib.redirect_stdout(out):
            await asyncio.gather(self.run_transfer(),m.locked(self.client,other,self.root/'healthy.safetensors',separate))
        self.assertEqual(self.dest.read_bytes(),self.raw)
        self.assertIn('0.0 MB/s',out.getvalue())
        self.assertTrue((self.root/'healthy.safetensors').is_file())
    async def test_restart(self):
        self.actions=['cut']
        with patch.object(m,'RETRIES',1),self.assertRaises(ExceptionGroup):await self.run_transfer()
        self.assertFalse(self.dest.exists())
        await self.run_transfer()
        self.assertEqual([s for u,s,e in self.log if e],[0,1300])
    async def test_bad_source(self):
        self.asset['urls']=[self.url+'/bad']
        with self.assertRaises(RuntimeError):await self.run_transfer()
        self.assertFalse(self.dest.exists())
    async def test_refused_nonzero_range_keeps_prefix(self):
        self.asset['urls'].append(self.url+'/c')
        self.actions=['cut','reject','ok']
        await self.run_transfer()
        self.assertEqual([(p,s) for p,s,e in self.log if e],
                         [('/a',0),('/b',1300),('/c',1300)])
        self.assertEqual(self.dest.read_bytes(),self.raw)
    async def test_changed_object(self):
        self.dest.write_bytes(b'old')
        self.actions=['changed']
        with self.assertRaises(ValueError):await self.run_transfer()
        self.assertEqual(self.dest.read_bytes(),b'old')
    async def test_multipart(self):
        self.actions=['cut','ok','ok']
        with patch.object(m,'pieces',return_value=3):await self.run_transfer()
        starts=[s for u,s,e in self.log if e]
        self.assertCountEqual(starts,[0,len(self.raw)//3,len(self.raw)*2//3,1300])
        self.assertEqual(self.dest.read_bytes(),self.raw)
    async def test_invalid_range(self):
        self.actions=['wrong','ok']
        await self.run_transfer()
        self.assertEqual([s for u,s,e in self.log if e],[0,0])
    async def test_exact_reconnect_below_50_while_bytes_arrive(self):
        count = 1_200_000
        header = f'{{"x":{{"dtype":"U8","shape":[{count}],"data_offsets":[0,{count}]}}}}'.encode()
        self.raw = struct.pack('<Q',len(header)) + header + bytes(count)
        self.asset.update(bytes=len(self.raw), sha256=hashlib.sha256(self.raw).hexdigest())
        self.actions = ['below50']
        out = io.StringIO()
        with patch.object(m,'WINDOW',.25),patch.object(m,'RATE',50_000_000),contextlib.redirect_stdout(out):
            await self.run_transfer()
        requests = [(path,start,end) for path,start,end in self.log if end > start]
        self.assertEqual([entry[0] for entry in requests], ['/a','/b'])
        self.assertEqual(requests[0][1], 0)
        resumed_at=requests[1][1]
        self.assertGreater(resumed_at,0)
        self.assertLess(resumed_at,len(self.raw))
        self.assertEqual(self.staged_prefix,self.raw[:resumed_at])
        self.assertIn(f"reconnect at {requests[1][1]}", out.getvalue())
        self.assertIn("below 50.0 MB/s minimum", out.getvalue())
        self.assertEqual(self.dest.read_bytes(),self.raw)

    async def test_multipart_finishing_hashes_as_it_assembles(self):
        out = io.StringIO()
        with patch.object(m,'pieces',return_value=3),contextlib.redirect_stdout(out):
            await self.run_transfer()
        self.assertIn('received; assembling and hashing',out.getvalue())
        self.assertIn('Installed and verified',out.getvalue())
        self.assertNotIn('0.0 MB/s',out.getvalue())
        self.assertEqual(self.dest.read_bytes(),self.raw)

    async def test_direct_stage_resumes_without_fetching_completed_ranges(self):
        payload = bytes((i//997) % 251 for i in range(200000))
        self.raw = self.raw[:-200000] + payload
        self.asset["sha256"] = hashlib.sha256(self.raw).hexdigest()
        self.actions = ["cut", "ok", "ok"]
        with patch.object(m, "DIRECT_STAGE_MIN", 1), patch.object(m, "pieces", return_value=3):
            with patch.object(m, "RETRIES", 1), self.assertRaises(ExceptionGroup):
                await self.run_transfer()
            stage, = self.stage.glob("*/direct-stage")
            self.assertEqual((stage/"range-0.cursor").read_text(), "1300")
            self.assertFalse(self.dest.exists())
            self.log.clear()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                await self.run_transfer()
            self.assertEqual([start for _,start,end in self.log if end], [1300])
            self.assertIn("hashing staged file", out.getvalue())
            self.assertNotIn("assembling and hashing", out.getvalue())
        self.assertEqual(self.dest.read_bytes(), self.raw)
        self.assertFalse(list(self.stage.rglob("assembled")))
        self.assertFalse(list(stage.glob("*.cursor")))

    async def test_direct_stage_retries_at_exact_offset_on_same_run(self):
        self.actions = ["cut", "ok", "ok"]
        with patch.object(m, "DIRECT_STAGE_MIN", 1), patch.object(m, "pieces", return_value=3):
            await self.run_transfer()
        requests = [(url,start) for url,start,end in self.log if end]
        self.assertCountEqual(requests, [("/a",0),("/a",len(self.raw)//3),
                                        ("/a",2*len(self.raw)//3),("/b",1300)])
        self.assertEqual(self.dest.read_bytes(), self.raw)

    async def test_direct_stage_rejects_bad_hash_and_preserves_destination(self):
        self.dest.write_bytes(b"old")
        self.actions = ["changed", "ok", "ok"]
        with patch.object(m, "DIRECT_STAGE_MIN", 1), patch.object(m, "pieces", return_value=3):
            with self.assertRaisesRegex(ValueError, "Integrity failed"):
                await self.run_transfer()
        self.assertEqual(self.dest.read_bytes(), b"old")

    async def test_direct_stage_honors_existing_legacy_pieces(self):
        stage = self.stage/(self.asset["sha256"]+"-"+str(len(self.raw))+"-3")
        stage.mkdir()
        (stage/"piece-0").write_bytes(self.raw[:1300])
        with patch.object(m, "DIRECT_STAGE_MIN", 1), patch.object(m, "pieces", return_value=3):
            await self.run_transfer()
        self.assertCountEqual([start for _,start,end in self.log if end],
                              [1300,len(self.raw)//3,2*len(self.raw)//3])
        self.assertEqual(self.dest.read_bytes(), self.raw)
        self.assertFalse((stage/"direct-stage").exists())

    async def test_production_window(self):
        self.actions=['slow25']
        out=io.StringIO()
        with contextlib.redirect_stdout(out):await self.run_transfer()
        spans=[s for u,s,e in self.log if e]
        self.assertEqual(len(spans),2)
        self.assertTrue(20<=spans[1]<=27,spans)
        self.assertGreaterEqual(out.getvalue().count('0.0 MB/s'),4)
        self.assertEqual(self.dest.read_bytes(),self.raw)
    def test_boundaries(self):
        self.assertEqual([m.pieces(n) for n in [1,400000000,400000001,1000000000,1000000001,8000000000,8000000001]],[1,1,2,2,3,3,4])
    async def test_character(self):
        from unittest.mock import MagicMock,AsyncMock
        fake=MagicMock()
        fake.get.return_value.__aenter__.return_value.status=200
        fake.get.return_value.__aenter__.return_value.json=AsyncMock(return_value={'sha':'d'*40,'siblings':[{'rfilename':'name.safetensors','size':457000000,'lfs':{'sha256':'f'*64}}]})
        with patch.dict('os.environ',{'HF_TOKEN':'fixture','CHARACTER_LORA_URL':'https://huggingface.co/test/private/resolve/main/name.safetensors'},clear=True):
            a=await m.character(fake)
            self.assertEqual(a['destination'],'loras/character/name.safetensors')
            self.assertIn('d'*40,a['urls'][0]);self.assertEqual(m.pieces(a['bytes']),2)
            self.assertFalse(m.headers_for('https://cdn.example.test'))
            self.assertEqual(fake.get.call_args.kwargs['headers']['Authorization'],'Bearer fixture')
class StartupRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_character(self):
        from unittest.mock import MagicMock
        client=MagicMock()
        with patch.dict('os.environ',{},clear=True):
            self.assertIsNone(await m.character(client))
        client.head.assert_not_called()
        client.get.assert_not_called()

    async def test_private_character_direct_identity(self):
        from unittest.mock import MagicMock
        client=MagicMock()
        head=client.head.return_value.__aenter__.return_value
        head.status=302
        head.headers={'X-Repo-Commit':'1'*40,'X-Linked-Etag':'"'+('e'*64)+'"','X-Linked-Size':'457000000'}
        with patch.dict('os.environ',{'HF_TOKEN':' fixture ','CHARACTER_LORA_URL':'https://huggingface.co/a/b/blob/main/private.safetensors'},clear=True):
            asset=await m.character(client)
        self.assertEqual(asset['bytes'],457000000)
        self.assertEqual(asset['urls'],['https://huggingface.co/a/b/resolve/'+('1'*40)+'/private.safetensors'])
        self.assertEqual(client.head.call_args.kwargs['headers'],{'Authorization':'Bearer fixture'})
        self.assertFalse(client.head.call_args.kwargs['allow_redirects'])
        client.get.assert_not_called()

    async def test_exact_workflow_character_destination(self):
        from unittest.mock import MagicMock
        name = "gr33n_KoO_000002250.safetensors"
        client = MagicMock()
        head = client.head.return_value.__aenter__.return_value
        head.status = 302
        head.headers = {"X-Repo-Commit":"1"*40,"X-Linked-Etag":'"'+("e"*64)+'"',"X-Linked-Size":"457000000"}
        with patch.dict("os.environ",{"CHARACTER_LORA_URL":f"https://huggingface.co/a/b/resolve/main/{name}"},clear=True):
            asset = await m.character(client)
        self.assertEqual(asset["destination"],f"loras/character/{name}")
        self.assertEqual(m.pieces(asset["bytes"]),2)

    def test_optional_seedvr2_weights(self):
        diT = {"destination":"SEEDVR2/seedvr2_ema_7b_fp16.safetensors","enable_env":"INSTALL_SEEDVR2"}
        self.assertEqual(m.enabled_assets([diT], {}),[])
        self.assertEqual(m.enabled_assets([diT], {"INSTALL_SEEDVR2":"0"}),[])
        self.assertEqual(m.enabled_assets([diT], {"INSTALL_SEEDVR2":"1"}),[diT])

    async def test_denied_character_diagnostic(self):
        from unittest.mock import MagicMock
        client=MagicMock()
        client.head.return_value.__aenter__.return_value.status=401
        client.get.return_value.__aenter__.return_value.status=401
        with patch.dict('os.environ',{'CHARACTER_LORA_URL':'https://huggingface.co/a/b/resolve/main/private.safetensors?secret=fixture'},clear=True):
            with self.assertRaisesRegex(m.InstallIssue,'identity lookup HTTP 401') as raised:
                await m.character(client)
        self.assertNotIn('fixture',str(raised.exception))

    def test_optional_civitai_asset_selection(self):
        public = {"destination":"loras/public.safetensors"}
        restricted = {"destination":"loras/private.safetensors","requires_token":"CIVITAI_TOKEN"}
        self.assertEqual(m.enabled_assets([public,restricted], {}),[public])
        self.assertEqual(m.enabled_assets([public,restricted], {"CIVITAI_TOKEN":"fixture"}),[public,restricted])

    def test_nonpublic_download_hosts(self):
        for url in ("https://127.0.0.1/a","https://169.254.169.254/a","https://[::1]/a","http://example.com/a"):
            with self.subTest(url=url),self.assertRaises(m.InstallIssue):
                m.check_url(url)


if __name__=="__main__":
    unittest.main(verbosity=2)
