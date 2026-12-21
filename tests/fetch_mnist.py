"""Fetch the fixed MNIST dataset while constructing the test image."""

import hashlib
import shutil
import sys
from pathlib import Path
from urllib.request import urlopen

URL = "https://storage.googleapis.com/tensorflow/tf-keras-datasets/mnist.npz"
SHA256 = "731c5ac602752760c8e48fbffcf8c3b850d9dc2a2aedcf2cc48468fc17b673d1"


directory = Path(sys.argv[1])
directory.mkdir(parents=True, exist_ok=True)
destination = directory / "mnist.npz"
temporary = destination.with_suffix(".tmp")
try:
    with urlopen(URL, timeout=60) as response, temporary.open("wb") as output:
        shutil.copyfileobj(response, output)
    if hashlib.sha256(temporary.read_bytes()).hexdigest() != SHA256:
        raise ValueError("MNIST download checksum mismatch")
    temporary.replace(destination)
finally:
    temporary.unlink(missing_ok=True)
