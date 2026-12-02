#!/usr/bin/env python3
"""Render a 35-second vertical DARKATLAS.OFC short from supplied original assets."""
import argparse
import subprocess
from pathlib import Path

DURATION = 35.0
FPS = 30
WIDTH = 1080
HEIGHT = 1920
SCENES = 6


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets", default="assets/darkatlas-episode-001")
    parser.add_argument("--subtitles", default="tiktok/DARKATLAS.OFC/episode-001/subtitles.srt")
    parser.add_argument("--output", default="output/DARKATLAS.OFC-episode-001.mp4")
    args = parser.parse_args()

    assets = Path(args.assets)
    subtitles = Path(args.subtitles)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    images = [assets / f"scene-{i:02d}.jpg" for i in range(1, SCENES + 1)]
    narration = assets / "atlas-01.mp3"
    ambience = assets / "ambience.mp3"
    missing = [str(p) for p in images + [narration, subtitles] if not p.is_file()]
    if missing:
        raise SystemExit("Missing required files:\n" + "\n".join(missing))

    segment = DURATION / SCENES
    cmd = ["ffmpeg", "-y"]
    for image in images:
        cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{segment:.6f}", "-i", str(image)]
    narration_index = len(images)
    cmd += ["-i", str(narration)]
    has_ambience = ambience.is_file()
    ambience_index = narration_index + 1
    if has_ambience:
        cmd += ["-stream_loop", "-1", "-i", str(ambience)]

    filters = []
    labels = []
    for i in range(SCENES):
        label = f"v{i}"
        filters.append(
            f"[{i}:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={WIDTH}:{HEIGHT},"
            f"zoompan=z='min(zoom+0.00045,1.06)':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d=1:s={WIDTH}x{HEIGHT}:fps={FPS},"
            f"trim=duration={segment:.6f},setpts=PTS-STARTPTS,setsar=1[{label}]"
        )
        labels.append(f"[{label}]")
    filters.append("".join(labels) + f"concat=n={SCENES}:v=1:a=0[vbase]")
    subtitle_path = subtitles.resolve().as_posix().replace(":", r"\:")
    filters.append(
        f"[vbase]subtitles='{subtitle_path}':"
        "force_style='FontName=DejaVu Sans,FontSize=17,PrimaryColour=&H00FFFFFF,"
        "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,"
        "Alignment=2,MarginV=150'[vout]"
    )
    if has_ambience:
        filters.append(
            f"[{narration_index}:a]volume=1.0[narr];"
            f"[{ambience_index}:a]volume=0.13[amb];"
            "[narr][amb]amix=inputs=2:duration=first:dropout_transition=2,"
            "apad=pad_dur=35,atrim=duration=35,alimiter=limit=0.95[aout]"
        )
    else:
        filters.append(f"[{narration_index}:a]volume=1.0,apad=pad_dur=35,atrim=duration=35,alimiter=limit=0.95[aout]")

    cmd += [
        "-filter_complex", ";".join(filters),
        "-map", "[vout]", "-map", "[aout]", "-t", str(DURATION),
        "-r", str(FPS), "-c:v", "libx264", "-preset", "medium",
        "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output)
    ]
    subprocess.run(cmd, check=True)
    print(f"Rendered: {output}")


if __name__ == "__main__":
    main()
