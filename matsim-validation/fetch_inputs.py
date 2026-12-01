#!/usr/bin/env python3
"""Fetch public pinned Berlin inputs, retaining upstream files unchanged."""
import json
from pathlib import Path
import subprocess
import urllib.request
from prepare import sha,write

HERE=Path(__file__).resolve().parent

def fetch(root=HERE/'input'):
    lock=json.loads((HERE/'source-lock.json').read_text());root=Path(root);root.mkdir(parents=True,exist_ok=True)
    repo=root/'matsim-berlin'
    if not repo.exists():
        subprocess.run(['git','clone','--filter=blob:none','--no-checkout',lock['repository'],str(repo)],check=True)
        subprocess.run(['git','fetch','--depth','1','origin',lock['commit']],cwd=repo,check=True)
        subprocess.run(['git','checkout','--detach',lock['commit']],cwd=repo,check=True)
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip()!=lock['commit']:
        raise ValueError('Existing source checkout has another commit; retain it and choose a fresh input directory')
    for source in lock['files']:
        path=root/source['file']
        if not path.exists():
            temp=path.with_suffix(path.suffix+'.download')
            with urllib.request.urlopen(source['url'],timeout=30) as response,temp.open('wb') as out:
                while chunk:=response.read(1024*1024):out.write(chunk)
            if sha(temp)!=source['sha256']:raise ValueError(f'Upstream source changed: {source["file"]}')
            temp.replace(path)
        if sha(path)!=source['sha256']:raise ValueError(f'Existing input hash mismatch: {path}')
        print('Verified',source['file'],flush=True)
    write(root/'download-receipts.json',lock['files'])

if __name__=='__main__':fetch()
