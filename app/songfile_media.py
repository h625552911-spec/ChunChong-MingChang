"""Media boundary for standalone songs. Only locally selected, fixed demuxers."""
import hashlib
import struct
import subprocess
import zlib

from . import audio
from .songfile_manifest import MAX_COVER, require

_ERR = "单曲音频编码或完整性检查失败"
_REV = bytes(int(f"{i:08b}"[::-1],2) for i in range(256))


def _run(args, timeout=600):
    cmd = [audio._tool("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error", "-xerror",
           "-abort_on", "empty_output", "-n", "-max_alloc", "67108864", "-threads", "1",
           "-filter_threads", "1", "-protocol_whitelist", "file", *args]
    try:
        subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=timeout, check=True,
                       creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
        raise ValueError(_ERR) from None


def jpeg(path):
    require(0<path.stat().st_size<=MAX_COVER,"单曲封面过大")
    with path.open("rb") as f:
        require(f.read(2)==b"\xff\xd8","单曲封面不是 JPEG")
        f.seek(-2,2)
        require(f.read(2)==b"\xff\xd9","单曲封面不完整")
    _run(["-max_pixels","16000000","-codec_whitelist","mjpeg","-f","mjpeg","-i",str(path),
          "-map","0:v:0","-frames:v","1","-f","null","-"],timeout=30)


def _read(f,n):
    data=f.read(n)
    require(len(data)==n,_ERR)
    return data


def _flac(f,frames):
    header=_read(f,42)
    require(header[:4]==b'fLaC' and header[4]&127==0 and header[5:8]==b'\0\0\x22', _ERR)
    fields=int.from_bytes(header[18:26],"big")
    require((fields>>44,fields>>41&7,fields>>36&31,fields&((1<<36)-1))==
            (48000,1,23,frames),"FLAC 须为 48 kHz、双声道、24 位且帧数吻合")
    done=header[4]&128
    for _ in range(64):
        if done:
            return header[26:42]
        meta=_read(f,4)
        done=meta[0]&128
        size=int.from_bytes(meta[1:],"big")
        require(meta[0]&127 in (1,2,3,4) and f.tell()+size<=1024**2,_ERR)
        if meta[0]&127==4:
            require(b"METADATA_BLOCK_PICTURE=" not in _read(f,size).upper(),_ERR)
        else:
            f.seek(size,1)
    raise ValueError(_ERR)


def _ogg(f,frames):
    # Check all physical pages, not just the granule stored in the last page.
    # Ogg uses non-reflected CRC32 with initial/final zero.
    serial = pre = None
    page = 0
    previous = 0
    while True:
        h=_read(f,27)
        require(h[:5]==b"OggS\0" and h[5]&~7==0 and h[26]>0,_ERR)
        granule,sid,seq,crc=struct.unpack_from("<qIII",h,6)
        require(seq==page and bool(h[5]&2)==(page==0) and page<=frames//120+8,_ERR)
        sizes=_read(f,h[26])
        body=_read(f,sum(sizes))
        check=(h[:22]+bytes(4)+h[26:]+sizes+body).translate(_REV)
        rev=zlib.crc32(check,0xffffffff)^0xffffffff
        require(int.from_bytes(rev.to_bytes(4,"little").translate(_REV),"big")==crc,
                "Ogg 音频页校验失败")
        if page==0:
            require(len(body)==19 and body[:10]==b"OpusHead\x01\x02" and body[18]==0
                    and int.from_bytes(body[12:16],"little")==48000 and granule==0,
                    "须为 48 kHz 双声道 Ogg Opus")
            serial=sid
            pre=int.from_bytes(body[10:12],"little")
        elif page==1:
            require(body.startswith(b"OpusTags") and b"METADATA_BLOCK_PICTURE=" not in body.upper()
                    and sizes[-1]!=255,_ERR)
        require(sid==serial and (granule==-1 or previous<=granule<=frames+pre),_ERR)
        previous=max(previous,granule)
        if h[5]&4:
            require(page>=2 and granule==frames+pre and sizes[-1]!=255 and not f.read(1),
                    "Ogg 音轨长度或结尾异常")
            return
        page+=1


def inspect(path,codec,frames):
    with path.open("rb") as f:
        if codec=="opus":
            return _ogg(f,frames)
        return _flac(f,frames)


def _wav(path,frames,md5=None):
    require(audio.wave_frames(path)==frames,"音轨帧数与歌曲不符")
    import numpy as np
    import soundfile as sf
    digest=hashlib.md5(usedforsecurity=False) if md5 and any(md5) else None
    count=0
    with sf.SoundFile(path) as sound:
        require(sound.samplerate==48000 and sound.channels==2 and sound.frames==frames,_ERR)
        for chunk in sound.blocks(blocksize=65536,dtype="float32"):
            require(np.isfinite(chunk).all(),"音轨含非有限采样值")
            if digest is not None:
                # FLAC's own STREAMINFO digest covers signed little-endian PCM.
                pcm=(chunk*8388608).astype("<i4").view("u1").reshape(-1,4)
                digest.update(pcm[:,:3].tobytes())
            count+=len(chunk)
    require(count==frames and (digest is None or digest.digest()==md5),_ERR)


def encode(source,dest,codec,gain,frames):
    _wav(source,frames)
    encoder=(["-c:a","libopus","-b:a","256k","-application","audio","-f","ogg"]
             if codec=="opus" else ["-c:a","flac","-sample_fmt","s32","-bits_per_raw_sample","24","-f","flac"])
    # Skip FFmpeg version tags and random Ogg serials so that identical input
    # and encoder versions produce stable resource hashes across exports.
    _run(["-codec_whitelist","pcm_f32le,pcm_s24le","-f","wav","-i",str(source),
          "-map","0:a:0","-vn","-sn","-dn","-map_metadata","-1","-threads","1",
          "-fflags","+bitexact","-flags:a","+bitexact",
          "-af",f"volume={gain:.17g}:precision=double","-ar","48000","-ac","2",
          *encoder,str(dest)])
    inspect(dest,codec,frames)


def decode(source,dest,codec,frames):
    md5=inspect(source,codec,frames)
    fmt="ogg" if codec=="opus" else "flac"
    _run(["-err_detect","crccheck+explode","-codec_whitelist",codec,"-f",fmt,"-i",str(source),
          "-map","0:a:0","-vn","-sn","-dn","-map_metadata","-1","-threads","1",
          "-fs",str(8*frames+4096),"-c:a","pcm_f32le","-f","wav",str(dest)])
    require(dest.stat().st_size<=8*frames+4096,_ERR)
    _wav(dest,frames,md5)
