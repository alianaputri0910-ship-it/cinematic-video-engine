"""Stock video provider — download free CC/PD videos from Wikimedia Commons & Internet Archive.

No API keys or registration required. Searches for real footage matching
the scene's visual prompt keywords.
"""

import asyncio
import httpx
import re
from pathlib import Path
from src.models.scene import VideoResult
from src.config import Config
from src.utils.ffmpeg import resolve_ffmpeg, run_ffmpeg
from src.utils.logger import setup_logger

# Common words to skip when extracting search keywords
STOP_WORDS = {
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "with", "by", "from",
    "is", "are", "was", "were", "be", "been", "being", "have", "has", "had",
    "do", "does", "did", "will", "would", "could", "should", "may", "might",
    "and", "or", "but", "not", "no", "so", "if", "then", "than", "that", "this",
    "it", "its", "he", "she", "they", "we", "i", "you", "my", "your", "his",
    "her", "our", "their", "me", "him", "us", "them", "what", "which", "who",
    "when", "where", "why", "how", "all", "each", "every", "both", "few", "more",
    "most", "other", "some", "such", "only", "own", "same", "too", "very",
    "can", "just", "should", "now", "cinematic", "widescreen", "framing",
    "professional", "color", "grading", "film", "grain", "depth", "field",
    "high", "production", "value", "broadcast", "quality", "resolution",
    "shot", "camera", "lighting", "pan", "dolly", "tracking", "zoom",
    "slow", "gentle", "dramatic", "soft", "golden", "hour", "natural",
    "motion", "movement", "parallax", "crane", "handheld", "static",
    "wide", "close", "up", "aerial", "overhead", "low", "angle",
}

USER_AGENT = "cinematic-video-engine/1.0 (contact@example.com)"


def extract_keywords(prompt: str, max_keywords: int = 7) -> str:
    """Extract search keywords from a visual prompt."""
    words = re.findall(r"[a-zA-Z]+", prompt.lower())
    keywords = [w for w in words if w not in STOP_WORDS and len(w) > 2]
    # Deduplicate while preserving order
    seen = set()
    unique = []
    for k in keywords:
        if k not in seen:
            seen.add(k)
            unique.append(k)
    return " ".join(unique[:max_keywords])


class StockVideoProvider:
    """Download free CC/PD videos from Wikimedia Commons and Internet Archive."""

    def __init__(self, config: Config):
        self.config = config
        self.logger = setup_logger(config.log_level)
        self._client = httpx.AsyncClient(timeout=60.0, follow_redirects=True, headers={
            "User-Agent": "cinematic-video-engine/1.0 (contact@example.com)",
            "Accept": "application/json",
        })
        self._cache_dir = Path(config.temp_dir) / "stock_cache"
        self._cache_dir.mkdir(parents=True, exist_ok=True)

    async def generate(self, prompt: str, duration_seconds: float, output_path: Path) -> VideoResult:
        """Search for and download a free stock video matching the prompt."""
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        # Keep the downloaded source separate: FFmpeg cannot read and write
        # the same MP4 path during normalization.
        source_path = output_path.with_name(f"{output_path.stem}_source.mp4")
        source_path.unlink(missing_ok=True)

        keywords = extract_keywords(prompt)
        self.logger.info(f"Stock search keywords: {keywords}")

        # Public media APIs can throttle shared GitHub-hosted runners.
        # Retry transient errors and allow archive searches enough time.
        video_path = await self._search_wikimedia(keywords, source_path)
        if video_path:
            result = await self._normalize(video_path, output_path, duration_seconds)
            source_path.unlink(missing_ok=True)
            return result

        video_path = await self._search_archive(keywords, source_path)
        if video_path:
            result = await self._normalize(video_path, output_path, duration_seconds)
            source_path.unlink(missing_ok=True)
            return result

        # Never silently substitute a flat-color mock for real footage.
        source_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"No suitable free stock footage found for scene prompt: {prompt[:180]}. "
            "Render stopped rather than producing placeholder visuals."
        )

    async def _get_with_retry(self, url: str, *, params=None, timeout=60.0):
        """GET with bounded exponential backoff for throttling and transient outages."""
        for attempt in range(4):
            try:
                response = await self._client.get(
                    url, params=params, timeout=httpx.Timeout(timeout)
                )
                if response.status_code == 429 or response.status_code >= 500:
                    retry_after = response.headers.get("Retry-After")
                    delay = min(float(retry_after), 30.0) if retry_after and retry_after.isdigit() else min(5.0 * (2 ** attempt), 30.0)
                    self.logger.warning(
                        f"Provider returned HTTP {response.status_code}; retrying in {delay:.0f}s "
                        f"(attempt {attempt + 1}/4)"
                    )
                    if attempt < 3:
                        await asyncio.sleep(delay)
                        continue
                response.raise_for_status()
                return response
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt == 3:
                    self.logger.warning(f"Provider request exhausted retries: {exc}")
                    return None
                delay = min(3.0 * (2 ** attempt), 20.0)
                self.logger.warning(f"Provider request failed ({exc}); retrying in {delay:.0f}s")
                await asyncio.sleep(delay)
            except httpx.HTTPStatusError as exc:
                self.logger.warning(f"Provider HTTP error: {exc}")
                return None
        return None

    async def _search_wikimedia(self, keywords: str, output_path: Path) -> Path | None:
        """Search Wikimedia Commons, retrying rate limits and trying a broader query."""
        query_terms = keywords.split()
        queries = [keywords]
        if len(query_terms) > 3:
            queries.append(" ".join(query_terms[:3]))
        for query in queries:
            params = {
                "action": "query",
                "generator": "search",
                "gsrsearch": query,
                "gsrnamespace": 6,
                "gsrlimit": 20,
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "format": "json",
            }
            resp = await self._get_with_retry(
                "https://commons.wikimedia.org/w/api.php", params=params, timeout=45.0
            )
            if not resp:
                continue
            try:
                pages = resp.json().get("query", {}).get("pages", {})
                for page in pages.values():
                    ii = page.get("imageinfo", [{}])[0]
                    mime = ii.get("mime", "")
                    url = ii.get("url")
                    size = ii.get("size", 0)
                    title = page.get("title", "")
                    if (not mime.startswith("video/") or not url or size > 120_000_000
                            or not self._title_matches(title, keywords)):
                        continue
                    self.logger.info(f"Found relevant Wikimedia video: {title}")
                    downloaded = await self._download(url, output_path)
                    if downloaded:
                        return downloaded
            except (ValueError, KeyError, TypeError) as exc:
                self.logger.warning(f"Could not parse Wikimedia response: {exc}")
        return None

    async def _search_archive(self, keywords: str, output_path: Path) -> Path | None:
        """Search Internet Archive with broader retries and bounded metadata lookups."""
        terms = keywords.split()
        query_variants = [
            " AND ".join(terms[:5]) if terms else "documentary",
            " OR ".join(terms[:4]) if terms else "documentary",
        ]
        seen_ids = set()
        for terms_query in query_variants:
            params = {
                "q": f"mediatype:movies AND ({terms_query})",
                "fl[]": ["identifier", "title"],
                "rows": 12,
                "output": "json",
            }
            resp = await self._get_with_retry(
                "https://archive.org/advancedsearch.php", params=params, timeout=90.0
            )
            if not resp:
                continue
            try:
                docs = resp.json().get("response", {}).get("docs", [])
            except ValueError:
                continue
            for doc in docs:
                ident = doc.get("identifier")
                if not ident or ident in seen_ids:
                    continue
                seen_ids.add(ident)
                meta_resp = await self._get_with_retry(
                    f"https://archive.org/metadata/{ident}", timeout=60.0
                )
                if not meta_resp:
                    continue
                try:
                    files = meta_resp.json().get("files", [])
                except ValueError:
                    continue
                candidates = []
                title = doc.get("title", "")
                for item in files:
                    name = item.get("name", "")
                    if not name.lower().endswith((".mp4", ".webm", ".ogv", ".mov")):
                        continue
                    size = item.get("size", 0)
                    size = int(size) if str(size).isdigit() else 0
                    # Reject unrelated records (concerts, anime, music, etc.)
                    # even when Archive's full-text search returns them.
                    if (size and size <= 120_000_000
                            and self._title_matches(f"{title} {name}", keywords)):
                        candidates.append((size, name))
                for _, name in sorted(candidates):
                    url = f"https://archive.org/download/{ident}/{name}"
                    self.logger.info(f"Found relevant Archive video: {title} / {name}")
                    downloaded = await self._download(url, output_path)
                    if downloaded:
                        return downloaded
        return None

    @staticmethod
    def _title_matches(title: str, keywords: str) -> bool:
        """Require visible subject overlap; avoid arbitrary full-text search hits."""
        title_words = set(re.findall(r"[a-z0-9]+", title.lower()))
        query_words = set(re.findall(r"[a-z0-9]+", keywords.lower()))
        aliases = {
            "countryside": {"country", "rural", "countryside"},
            "rural": {"country", "road", "rural"},
            "countryside": {"country", "rural"},
            "phone": {"mobile", "telephone", "smartphone", "phone"},
            "glass": {"glass", "shard", "broken"},
            "japanese": {"japan", "tokyo", "japanese"},
            "corridor": {"hallway", "corridor", "tunnel"},
            "glitch": {"glitch", "digital", "computer", "signal"},
            "memory": {"memory", "brain", "neural"},
        }
        expanded = set(query_words)
        for word in query_words:
            expanded.update(aliases.get(word, set()))
        # Ignore vague mood words: a match must identify the subject.
        generic = {"mysterious", "real", "world", "blue", "atmospheric", "fog",
                   "cinematic", "documentary", "night", "dark", "subtle"}
        specific = expanded - generic
        return bool(title_words & specific)

    async def _download(self, url: str, output_path: Path) -> Path | None:
        """Download only a valid media file with an actual video stream."""
        try:
            async with self._client.stream("GET", url, timeout=httpx.Timeout(120.0)) as resp:
                resp.raise_for_status()
                with open(output_path, "wb") as f:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        f.write(chunk)
            if output_path.exists() and output_path.stat().st_size > 1000:
                ffprobe = self.config.ffprobe_path
                proc = await asyncio.create_subprocess_exec(
                    ffprobe, "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=codec_type", "-of", "default=nw=1:nk=1",
                    str(output_path),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                stdout, _ = await proc.communicate()
                if proc.returncode == 0 and b"video" in stdout:
                    self.logger.info(f"Downloaded valid video: {output_path} ({output_path.stat().st_size} bytes)")
                    return output_path
                self.logger.warning(f"Rejected download without a readable video stream: {url}")
                output_path.unlink(missing_ok=True)
        except Exception as e:
            self.logger.warning(f"Download failed: {e}")
            if output_path.exists():
                output_path.unlink()
        return None

    async def _normalize(self, video_path: Path, output_path: Path, duration_seconds: float) -> VideoResult:
        """Normalize downloaded video to 1920x1080, 30fps, H.264."""
        ffmpeg = await resolve_ffmpeg(self.config.ffmpeg_path)
        # Trim or loop to match requested duration
        args = [
            ffmpeg, "-y", "-stream_loop", "-1", "-i", str(video_path),
            "-vf", "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,setsar=1,fps=30",
            "-t", str(duration_seconds),
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-an", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(output_path),
        ]
        rc, stdout, stderr = await run_ffmpeg(args)
        if rc != 0:
            self.logger.warning(f"Normalize failed: {stderr[-300:]}")
            raise RuntimeError(
                f"Stock footage normalization failed; refusing placeholder output: {stderr[-300:]}"
            )
        duration_ms = int(duration_seconds * 1000)
        return VideoResult(file=str(output_path), duration_ms=duration_ms, provider="stock")

    async def close(self):
        await self._client.aclose()
