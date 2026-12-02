# DARKATLAS.OFC — TikTok Shorts Studio

A separate 9:16 production lane adapted from the existing MYSTERY VERSE / Cinematic Video Engine workflow. Existing YouTube 16:9 workflows remain unchanged.

## Defaults
- TikTok, 35 seconds, 1080×1920, 30 fps, H.264 MP4
- Indonesian narration, ATLAS-01 voice profile
- Separate SRT subtitle source, burned at render time
- Six original scene images with no embedded typography
- Rp0 target using FFmpeg and GitHub Actions

## Episode 001
- Script: episode-001/script.txt
- Storyboard: episode-001/storyboard.md
- Subtitle draft: episode-001/subtitles.srt

## Required media
Add six original stills and approved ATLAS-01 narration to assets/darkatlas-episode-001/:
scene-01.jpg through scene-06.jpg, and atlas-01.mp3.
Optional ambience: ambience.mp3.

The workflow validates inputs, adds subtle camera movement, mixes narration with optional ambience, burns separate subtitles, checks the final MP4, and uploads the artifact.

## Run from Android
Open Actions, select “DARKATLAS.OFC — TikTok 35s”, then choose “Run workflow”. Download the MP4 from the completed run's Artifacts section.

The workflow does not fabricate ATLAS-01 audio or source visuals; those assets must be supplied. Dramatized scenes must not be represented as authentic CCTV evidence.
