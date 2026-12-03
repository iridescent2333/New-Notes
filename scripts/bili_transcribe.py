"""Transcribe publicly accessible Bilibili video audio on this computer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(os.environ.get("THIRD_BRAIN_BILI_HOME", ROOT / "仅本机" / "bilibili"))
DEFAULT_MODEL = Path(r"D:\55555\Sol-Second-Brain\B站收藏库\.local\models\models--mobiuslabsgmbh--faster-whisper-large-v3-turbo")
BVID = re.compile(r"BV[A-Za-z0-9]{10}")


def model_dir(root):
    refs = root / "refs" / "main"
    if (root / "model.bin").is_file():
        return root
    if refs.is_file():
        snapshot = root / "snapshots" / refs.read_text(encoding="utf8").strip()
        if (snapshot / "model.bin").is_file():
            return snapshot
    raise FileNotFoundError("本机 Whisper 模型不存在")


def get_view(bvid):
    url = "https://api.bilibili.com/x/web-interface/view?" + urlencode({"bvid": bvid})
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"})
    with urlopen(request, timeout=25) as response:
        obj = json.load(response)
    if obj.get("code") != 0 or not obj.get("data", {}).get("pages"):
        raise ValueError("视频信息不可用")
    return obj["data"]


def transcribe(bvid, model_root):
    import av
    import numpy as np
    from faster_whisper import WhisperModel

    view = get_view(bvid)
    target = HOME / "transcripts" / (bvid + ".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    model = WhisperModel(str(model_dir(model_root)), device="cpu", compute_type="int8",
                         cpu_threads=8, local_files_only=True)
    parts = []
    with tempfile.TemporaryDirectory(prefix="bili-audio-", dir=HOME) as scratch:
        for page in view["pages"]:
            number = int(page["page"])
            template = str(Path(scratch) / f"p{number}.%(ext)s")
            subprocess.run([sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
                            "--quiet", "-f", "bestaudio", "-o", template, "--",
                            f"https://www.bilibili.com/video/{bvid}/?p={number}"],
                           check=True, timeout=1200, stdin=subprocess.DEVNULL)
            audio = next(Path(scratch).glob(f"p{number}.*"))
            with audio.open("rb") as stream:
                sha = hashlib.file_digest(stream, "sha256").hexdigest()
            with av.open(str(audio), mode="r") as container:
                resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
                frames = [converted.to_ndarray().ravel() for frame in container.decode(audio=0)
                          for converted in resampler.resample(frame)]
                frames.extend(converted.to_ndarray().ravel() for converted in resampler.resample(None))
            if not frames:
                raise ValueError(f"P{number} 缺少音频")
            samples = np.concatenate(frames).astype(np.float32) / 32768
            segments, info = model.transcribe(samples, beam_size=2, vad_filter=True,
                                               condition_on_previous_text=False)
            expected = int(page["duration"])
            if abs(info.duration - expected) > max(5, expected * 0.02):
                raise ValueError(f"P{number} 音频时长与平台不符")
            rows = [{"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip(),
                     "avg_logprob": s.avg_logprob, "no_speech_prob": s.no_speech_prob}
                    for s in segments if s.text.strip()]
            if not rows:
                raise ValueError(f"P{number} 未生成转写")
            parts.append({"page": number, "cid": page["cid"], "title": page["part"],
                          "duration_seconds": expected, "audio_duration_seconds": round(info.duration, 3),
                          "audio_sha256": sha, "method": "local_asr", "language": info.language,
                          "segments": rows})
    result = {"schema_version": 1, "bvid": bvid, "url": f"https://www.bilibili.com/video/{bvid}/",
              "title": view["title"], "author": view["owner"]["name"],
              "completeness": "all_audio_processed_asr_unreviewed", "parts": parts}
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    os.replace(temporary, target)
    print(f"{bvid}: 已转写 {len(parts)} 个分P，待核查")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bvid")
    parser.add_argument("--model-dir", type=Path, default=DEFAULT_MODEL)
    args = parser.parse_args()
    if not BVID.fullmatch(args.bvid):
        parser.error("BV 号格式错误")
    HOME.mkdir(parents=True, exist_ok=True)
    transcribe(args.bvid, args.model_dir)


if __name__ == "__main__":
    main()
