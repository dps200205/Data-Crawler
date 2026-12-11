"""Resume interrupted originals when the CDN supplies a stable range validator."""
from contextlib import contextmanager
import hashlib
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from sources import UA
from network import check_cooldown, http_error


@contextmanager
def transfer_lock(path):
    with path.open('a+b') as f:
        if f.tell()==0:
            f.write(b'0')
            f.flush()
        if os.name=='nt':
            import msvcrt
            deadline=time.monotonic()+180
            while True:
                f.seek(0)
                try:
                    msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                    break
                except OSError:
                    if time.monotonic()>=deadline:
                        raise RuntimeError('Original is still being downloaded')
                    time.sleep(.3)
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            fcntl.flock(f,fcntl.LOCK_EX)
            yield


def original(root,url):
    folder=root/'.design-refs'/'transfers'
    folder.mkdir(parents=True,exist_ok=True)
    key=hashlib.sha256(url.encode()).hexdigest()
    part=folder/(key+'.part')
    header=folder/(key+'.headers')
    complete=folder/(key+'.ready')
    client=shutil.which('curl.exe') or shutil.which('curl')
    if not client:
        raise RuntimeError('curl is required')
    with transfer_lock(folder/(key+'.lock')):
        if complete.is_file():
            return complete
        check_cooldown(url)
        validator=''
        if part.is_file() and part.stat().st_size and header.is_file():
            headers=header.read_text(encoding='latin1').strip().split('\n\n')[-1]
            for field in ('etag','last-modified'):
                found=re.search('^'+field+r':\s*(.+?)\s*$',headers,re.I|re.M)
                if found and not found[1].startswith('W/'):
                    validator=found[1]
                    break
        args=[client,'-fsSL','--proto','=https','--proto-redir','=https','--max-redirs','5',
              '--connect-timeout','9','--max-time','100','-A',UA,'-D',str(header),'-o',str(part),'--write-out','%{http_code}']
        for attempt in range(2):
            resume=['-C','-','-H','If-Range: '+validator] if validator else []
            result=subprocess.run([*args,*resume,url],capture_output=True)
            status=int(result.stdout.strip()) if result.stdout.strip().isdigit() else 0
            if status in (401,403,405,429,503):
                header_text=header.read_text('latin1').strip().split('\n\n')[-1] if header.exists() else ''
                fields={k.lower():v.strip() for line in header_text.splitlines() if ':' in line for k,v in [line.split(':',1)]}
                raise http_error(url,status,fields)
            if result.returncode==0:
                from PIL import Image
                try:
                    with Image.open(part) as im:
                        im.verify()
                    with Image.open(part) as im:
                        im.load()
                except OSError:
                    part.unlink(missing_ok=True)
                    if attempt:
                        raise
                    validator=''
                    continue
                os.replace(part,complete)
                return complete
            if validator and result.returncode in (22,33,36):
                validator=''
                continue
            if status>=400:
                raise http_error(url,status)
            raise RuntimeError(result.stderr.decode('utf8','replace').strip())
    raise RuntimeError('Could not complete original download')

