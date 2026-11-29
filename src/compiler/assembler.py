"""Video assembler — FFmpeg stitching, audio overlay, subtitle burning."""

import asyncio
from pathlib import Path
from typing import List
from src.models.scene import Scene
from src.config import Config
from src.utils.ffmpeg import resolve_ffmpeg, run_ffmpeg, probe_duration
from src.utils.file_manager import ensure_dir
from src.audio.subtitle import generate_ass


async def assemble(scenes: List[Scene], output_dir: Path, config: Config, subtitles: bool = True) -> Path:
    """Assemble final video from scenes: normalize → concat → audio overlay → subtitle burn.

    Returns path to final .mp4.
    """
    output_dir = Path(output_dir)
    ensure_dir(output_dir)
    tmp_dir = output_dir / ".tmp"
    ensure_dir(tmp_dir)

    ffmpeg = await resolve_ffmpeg(config.ffmpeg_path)

    # 1. Normalize all clips
    from src.compiler.normalizer import normalize_all
    clips = [Path(s.video_file) for s in scenes if s.video_file]
    normalized = await normalize_all(clips, tmp_dir / "normalized", config)

    # 2. Join scenes with short cross-dissolves instead of abrupt hard cuts.
    concat_output = tmp_dir / "concat.mp4"
    if len(normalized) == 1:
        args = [ffmpeg, "-y", "-i", str(normalized[0]), "-c", "copy", str(concat_output)]
    else:
        durations = [await probe_duration(str(p), config.ffprobe_path) for p in normalized]
        transition = 0.45
        graph = []
        cumulative = durations[0]
        previous = "[0:v]"
        for i in range(1, len(normalized)):
            output_label = f"[v{i}]"
            offset = max(0.0, cumulative - transition * i)
            graph.append(
                f"{previous}[{i}:v]xfade=transition=fade:duration={transition}:"
                f"offset={offset:.3f}{output_label}"
            )
            previous = output_label
            cumulative += durations[i]
        # xfade overlaps picture; restore the overlapped time with a final
        # held frame so the complete narration is never shortened.
        hold = transition * (len(normalized) - 1)
        graph.append(f"{previous}tpad=stop_mode=clone:stop_duration={hold:.3f}[vout]")
        args = [ffmpeg, "-y"]
        for clip in normalized:
            args += ["-i", str(clip)]
        args += ["-filter_complex", ";".join(graph), "-map", "[vout]",
                 "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                 "-pix_fmt", "yuv420p", str(concat_output)]
    rc, _, stderr = await run_ffmpeg(args)
    if rc != 0:
        raise RuntimeError(f"FFmpeg crossfade assembly failed: {stderr[-500:]}")

    # 3. Generate ASS subtitles if enabled
    ass_path = None
    if subtitles:
        ass_path = tmp_dir / "subtitles.ass"
        generate_ass(scenes, config, ass_path)

    # 4. Build audio track: concatenate per-scene audio with silence padding
    audio_concat_list = tmp_dir / "audio_concat_list.txt"
    audio_segments = []
    for scene in scenes:
        video_dur = scene.video_duration_ms or int(scene.estimated_duration * 1000)
        if scene.audio_file and Path(scene.audio_file).exists():
            audio_segments.append(f"file '{Path(scene.audio_file).resolve()}'")
            # Pad with silence if audio shorter than video
            gap = video_dur - scene.audio_duration_ms
            if gap > 100:
                silence_path = tmp_dir / f"silence_{scene.index}.mp3"
                silence_args = [ffmpeg, "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                                "-t", str(gap / 1000), "-c:a", "libmp3lame", "-q:a", "4", str(silence_path)]
                await run_ffmpeg(silence_args)
                if silence_path.exists():
                    audio_segments.append(f"file '{silence_path.resolve()}'")
        else:
            # No audio for this scene — generate silence for full video duration
            silence_path = tmp_dir / f"silence_{scene.index}.mp3"
            silence_args = [ffmpeg, "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                            "-t", str(video_dur / 1000), "-c:a", "libmp3lame", "-q:a", "4", str(silence_path)]
            await run_ffmpeg(silence_args)
            if silence_path.exists():
                audio_segments.append(f"file '{silence_path.resolve()}'")

    if not audio_segments:
        # Fallback: generate 1 second of silence
        silence_path = tmp_dir / "silence_fallback.mp3"
        await run_ffmpeg([ffmpeg, "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                          "-t", "1", "-c:a", "libmp3lame", str(silence_path)])
        audio_segments.append(f"file '{silence_path.resolve()}'")

    audio_concat_list.write_text("\n".join(audio_segments), encoding="utf-8")

    audio_track = tmp_dir / "audio_track.mp3"
    args = [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(audio_concat_list), "-c:a", "libmp3lame", "-q:a", "2", str(audio_track)]
    rc, _, stderr = await run_ffmpeg(args)
    if rc != 0:
        raise RuntimeError(f"FFmpeg audio concat failed: {stderr[-500:]}")

    # 5. Generate an original, royalty-free atmospheric drone bed locally.
    # No external music API or copyrighted track is used.
    total_seconds = max(1.0, sum(s.audio_duration_ms for s in scenes) / 1000.0)
    bed_path = tmp_dir / "atmospheric_bed.m4a"
    fade_out_start = max(0.0, total_seconds - 6.0)
    bed_filter = (
        "[0:a]lowpass=f=190,volume=0.42[noise];"
        "[1:a]volume=0.025[tone];"
        "[noise][tone]amix=inputs=2:duration=longest,"
        f"afade=t=in:st=0:d=3,afade=t=out:st={fade_out_start:.3f}:d=6[bed]"
    )
    args = [
        ffmpeg, "-y",
        "-f", "lavfi", "-i",
        f"anoisesrc=color=brown:sample_rate=48000:amplitude=0.12:duration={total_seconds:.3f}",
        "-f", "lavfi", "-i",
        f"sine=frequency=52:sample_rate=48000:duration={total_seconds:.3f}",
        "-filter_complex", bed_filter, "-map", "[bed]",
        "-c:a", "aac", "-b:a", "160k", str(bed_path),
    ]
    rc, _, stderr = await run_ffmpeg(args)
    if rc != 0:
        raise RuntimeError(f"Atmospheric bed generation failed: {stderr[-500:]}")

    # 6. Build quiet scene-aware ambience and small story-specific cues.
    ambience_files = []
    scene_offset = 0.0
    for scene in scenes:
        duration = max(0.25, scene.audio_duration_ms / 1000.0)
        narration = scene.narration_text.lower()
        amb_path = tmp_dir / f"ambience_{scene.index:03d}.m4a"
        inputs = [
            ffmpeg, "-y", "-f", "lavfi", "-i",
            f"anoisesrc=color=pink:sample_rate=48000:amplitude=0.035:duration={duration:.3f}",
        ]
        if any(word in narration for word in ("jalan", "mobil", "pengemudi", "perjalanan")):
            graph = "[0:a]lowpass=f=180,volume=0.42,afade=t=in:st=0:d=1[a]"
            inputs += ["-filter_complex", graph, "-map", "[a]"]
        elif any(word in narration for word in ("gelas", "pecah", "pecahan")):
            inputs += ["-f", "lavfi", "-i", "sine=frequency=1450:sample_rate=48000:duration=0.22"]
            graph = (
                "[0:a]lowpass=f=320,volume=0.18[room];"
                "[1:a]afade=t=out:st=0.02:d=0.20,adelay=1100|1100,volume=0.12[glass];"
                f"[room][glass]amix=inputs=2:duration=longest,atrim=duration={duration:.3f}[a]"
            )
            inputs += ["-filter_complex", graph, "-map", "[a]"]
        elif any(word in narration for word in ("pesan", "ponsel", "notifikasi", "telepon")):
            inputs += [
                "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=0.13",
                "-f", "lavfi", "-i", "sine=frequency=1175:sample_rate=48000:duration=0.13",
            ]
            graph = (
                "[0:a]lowpass=f=320,volume=0.14[room];"
                "[1:a]afade=t=out:st=0.02:d=0.11,adelay=1300|1300,volume=0.13[n1];"
                "[2:a]afade=t=out:st=0.02:d=0.11,adelay=1550|1550,volume=0.11[n2];"
                f"[room][n1][n2]amix=inputs=3:duration=longest,atrim=duration={duration:.3f}[a]"
            )
            inputs += ["-filter_complex", graph, "-map", "[a]"]
        else:
            graph = (
                "[0:a]lowpass=f=260,volume=0.20,"
                f"afade=t=in:st=0:d=1,afade=t=out:st={max(0.0, duration-1.5):.3f}:d=1[a]"
            )
            inputs += ["-filter_complex", graph, "-map", "[a]"]
        inputs += ["-t", f"{duration:.3f}", "-c:a", "aac", "-b:a", "96k", str(amb_path)]
        rc, _, stderr = await run_ffmpeg(inputs)
        if rc != 0:
            raise RuntimeError(f"Scene ambience generation failed for {scene.id}: {stderr[-300:]}")
        ambience_files.append(amb_path)
        scene_offset += duration

    ambience_list = tmp_dir / "ambience_concat.txt"
    ambience_list.write_text(
        "\n".join(f"file '{p.resolve()}'" for p in ambience_files), encoding="utf-8"
    )
    ambience_track = tmp_dir / "ambience_track.m4a"
    args = [
        ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(ambience_list),
        "-c:a", "aac", "-b:a", "96k", str(ambience_track),
    ]
    rc, _, stderr = await run_ffmpeg(args)
    if rc != 0:
        raise RuntimeError(f"Scene ambience concat failed: {stderr[-400:]}")

    # 7. Mix narration, original score and quiet scene-aware sound design.
    mixed_audio = tmp_dir / "mixed_audio.m4a"
    mix_filter = (
        "[0:a]volume=1.0[narr];[1:a]volume=0.30[bed];"
        "[2:a]volume=0.35[amb];"
        "[narr][bed][amb]amix=inputs=3:duration=first:dropout_transition=2,"
        "alimiter=limit=0.95[a]"
    )
    args = [
        ffmpeg, "-y", "-i", str(audio_track), "-i", str(bed_path),
        "-i", str(ambience_track),
        "-filter_complex", mix_filter, "-map", "[a]",
        "-c:a", "aac", "-b:a", "192k", str(mixed_audio),
    ]
    rc, _, stderr = await run_ffmpeg(args)
    if rc != 0:
        raise RuntimeError(f"Audio mix failed: {stderr[-500:]}")

    # 7. Mix final video + complete audio.
    mixed_output = tmp_dir / "mixed.mp4"
    args = [ffmpeg, "-y", "-i", str(concat_output), "-i", str(mixed_audio),
            "-c:v", "copy", "-c:a", "copy", "-shortest", str(mixed_output)]
    rc, _, stderr = await run_ffmpeg(args)
    if rc != 0:
        raise RuntimeError(f"FFmpeg mux failed: {stderr[-500:]}")

    # 6. Burn subtitles
    final_output = output_dir / "final_video.mp4"
    if subtitles and ass_path and ass_path.exists():
        # Escape path for FFmpeg subtitles filter (colon in drive letter needs escaping)
        ass_path_str = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
        args = [ffmpeg, "-y", "-i", str(mixed_output),
                "-vf", f"subtitles='{ass_path_str}'",
                "-c:v", "libx264", "-crf", "18", "-preset", "medium",
                "-c:a", "copy", "-movflags", "+faststart", str(final_output)]
        rc, _, stderr = await run_ffmpeg(args)
        if rc != 0:
            raise RuntimeError(f"FFmpeg subtitle burn failed: {stderr[-500:]}")
    else:
        # Just copy with faststart
        args = [ffmpeg, "-y", "-i", str(mixed_output), "-c", "copy", "-movflags", "+faststart", str(final_output)]
        rc, _, stderr = await run_ffmpeg(args)
        if rc != 0:
            raise RuntimeError(f"FFmpeg final copy failed: {stderr[-500:]}")

    return final_output
