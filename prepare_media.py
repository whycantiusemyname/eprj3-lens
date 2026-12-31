"""Build the two browser streams from the published, checksum-pinned Iris film."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import tempfile

import imageio_ffmpeg

SOURCE = "https://github.com/whycantiusemyname/eprj3-lens/releases/download/demo-iris/eprj3-lens-iris.mp4"
SHA256 = "1d0f67e927acc16991586ce2d6b5de0d35ae7902b02bcd563db3b899e6fd6ee1"
DEST = Path(__file__).resolve().parent / "public" / "media"


def transcode(source: Path) -> None:
    digest = sha256()
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != SHA256:
        raise ValueError("Unexpected demo-iris video. Check the release before publishing.")

    DEST.mkdir(exist_ok=True)
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    for name, filters, level, crf, rate, buf, gop, sound in (
        ("small", "fps=30,scale=1280:720:flags=lanczos,setsar=1", "3.1", "20.5", "2100k", "3700k", "60", "112k"),
        ("hd", "setsar=1", "4.2", "20", "5600k", "8800k", "120", "144k"),
    ):
        target = DEST / f"iris-{name}.mp4"
        print(f"Building {target.name}", flush=True)
        subprocess.run([
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(source),
            "-map", "0:v:0", "-map", "0:a:0", "-map_chapters", "-1", "-map_metadata", "-1",
            "-c:v", "libx264", "-threads", "8", "-preset", "slow", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ac", "2", "-ar", "48000", "-vf", filters, "-profile:v", "high",
            "-level:v", level, "-crf", crf, "-maxrate", rate, "-bufsize", buf, "-g", gop, "-b:a", sound,
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            "-movflags", "+faststart", "-metadata", "title=eprj3-lens", str(target),
        ], check=True)
        with target.open("rb") as movie:
            first_mb = movie.read(1024**2)
        if not 0 < first_mb.find(b"moov") < first_mb.find(b"mdat"):
            raise ValueError(f"{name}: missing front-loaded MP4 index")
        print(f"{target.name}: {target.stat().st_size:,} bytes", flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        transcode(Path(sys.argv[1]))
    else:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "demo-iris.mp4"
            subprocess.run(["curl", "-q", "-fsSL", "--retry", "3", "--max-time", "300",
                            "--proto", "=https", "-o", str(path), SOURCE], check=True)
            transcode(path)
