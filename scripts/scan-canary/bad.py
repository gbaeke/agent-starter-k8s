"""Known-bad Python for the scan canary (README.md). Never imported."""

import pickle
import subprocess

import requests


def bad(command: str, data: bytes, url: str, code: str) -> None:
    subprocess.call(command, shell=True)
    pickle.loads(data)
    requests.get(url, verify=False, timeout=5)
    eval(code)
