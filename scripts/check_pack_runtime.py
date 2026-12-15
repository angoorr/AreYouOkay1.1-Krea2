from importlib.metadata import packages_distributions, version

import cv2
import numpy as np
import piexif
import sam2
import segment_anything
import spandrel
import torch
import ultralytics

if version("sam-2") != "1.0":
    raise RuntimeError(f"Unexpected sam-2 distribution version: {version('sam-2')}")
providers = packages_distributions().get("cv2", [])
if sorted(providers) != ["opencv-python"]:
    raise RuntimeError(f"Expected one OpenCV provider, found {providers}")
if cv2.dilate(np.ones((3, 3), dtype=np.uint8), np.ones((1, 1), dtype=np.uint8)).sum() != 9:
    raise RuntimeError("OpenCV dilation failed")
if torch.version.cuda != "13.0":
    raise RuntimeError(f"Expected CUDA 13.0 torch, found {torch.version.cuda}")
