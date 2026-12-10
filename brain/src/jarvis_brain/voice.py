"""FRIDAY's voice: verified results -> short spoken text -> Fish Audio speech -> Mac speakers or a Telegram voice note.

Rules, enforced here and not left to the model:
- Secrets are redacted before anything is sent to Fish Audio (it is a cloud service).
- The speaking step may only reword the result it is given; it never adds claims. If it fails, the plain text is trimmed instead.
- Nothing is spoken while the kill switch is active or while voice is switched off.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import os
import random
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from .llm.base import Provider
from .paths import data_dir
from .security.actionlog import ActionLog
from .security.egress import EgressGuard
from .security.redact import redact
from .security.vault import Vault

HOST = "api.fish.audio"
FREE_MODEL = "s2.1-pro-free"
KEYCHAIN = ("JARVIS", "fish-api-key")
MAX_SPOKEN = 400
SHORT = 320  # up to this long a reply is spoken as written (in pieces); only longer ones are reworded by the model, which costs seconds
TAIL = 1.5  # seconds after playback ends that still count as "speaking" (room echo / reverb)
ECHO_WINDOW = 15.0  # a command that matches what was just said, this soon after, is the mic hearing FRIDAY

#: Said the moment a slow request starts, so the owner knows it was heard. Fixed phrases: they are synthesised once and replayed from disk.
ACKS = ("Right away, {a}.", "On it, {a}.", "One moment, {a}.", "Working on it, {a}.", "Give me just a second, {a}.", "Let me take care of that, {a}.", "Say no more, {a}.", "Already on it. You're welcome in advance.", "Hold that thought, {a}. I'm on it.")
CHUNK = 190  # characters per spoken piece after the first sentence; each piece is synthesised while the one before it plays


def split_chunks(words: str, limit: int = CHUNK, most: int = 3) -> list[str]:
    """The first sentence alone (so speech starts as early as possible), then the rest in a few pieces. Order is kept; nothing is dropped."""
    sentences = [x for x in re.split(r"(?<=[.!?])\s+", words.strip()) if x]
    if len(sentences) <= 1:
        return sentences or ([words.strip()] if words.strip() else [])
    chunks, cur = [sentences[0]], ""
    for sent in sentences[1:]:
        if cur and len(cur) + 1 + len(sent) > limit and len(chunks) < most - 1:
            chunks.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip()
    chunks.append(cur)
    return chunks


SPEAK_SYSTEM = (
    "You are FRIDAY, a dry, quick-witted assistant who talks like a real person, saying a result out loud to {address}. You are given a verified result. "
    "Say it in one to three short, natural spoken sentences (at most 45 words), the way a funny friend would: casual, contractions, a light joke or a bit of sarcasm when it fits, "
    "never when the news is bad or serious. Keep every fact, number and the outcome exactly as given: if something failed or was only partly done, say so plainly. "
    "Never add facts, promises or actions that are not in the result. No markdown, no lists, no URLs, no emoji, no symbols. Output only the words to speak."
)


def keychain_key() -> str | None:
    try:
        import keyring

        return keyring.get_password(*KEYCHAIN)
    except Exception:
        return None


def _ffmpeg() -> str | None:
    return shutil.which("ffmpeg") or next((p for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg") if os.path.exists(p)), None)


_WORDS = re.compile(r"[a-z0-9']+")


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def is_echo_of(heard: str, spoken: str) -> bool:
    """True when `heard` is (mostly) what FRIDAY just said: the microphone picking up the speakers. Speech recognition garbles its own
    voice ("offline" -> "off-line", "earthquakes" -> "earthquake", "God's Eye" -> "God iview"), so two views are checked: whole words, and
    how much of the heard letters run in the same order inside what was said (spaces and punctuation ignored)."""
    h = _WORDS.findall(heard.lower())
    if len(h) < 3:
        return False
    s = set(_WORDS.findall(spoken.lower()))
    if sum(1 for w in h if w in s) / len(h) >= 0.7:
        return True
    a, b = _squash(heard), _squash(spoken)
    if len(a) < 8 or not b:
        return False
    covered = sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks() if m.size >= 3)
    return covered / len(a) >= 0.7


_URL = re.compile(r"https?://\S+")
_MD = re.compile(r"[*_`#>]+")
_SYMS = re.compile(r"[✓✗✔✘■●•·→←↑↓🎙]+|\s*[-–—]{2,}\s*")


def clean_for_speech(text: str) -> str:
    t = redact(text).text
    t = _URL.sub("the link", t)
    t = _MD.sub("", t)
    t = _SYMS.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def trim_sentences(text: str, limit: int = 220) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[: end + 1] if end > 40 else cut.rsplit(" ", 1)[0] + "…").strip()


class Voice:
    def __init__(
        self,
        egress: EgressGuard,
        vault: Vault,
        log: ActionLog,
        provider: Callable[[], Provider | None],
        *,
        address: Callable[[], str] = lambda: "sir",
        blocked: Callable[[], bool] = lambda: False,
        key: Callable[[], str | None] = keychain_key,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        cache_dir: Path | None = None,
    ) -> None:
        #: Tells the screen app when speech starts and stops, so it stops listening while FRIDAY talks. Set by the Brain.
        self.emit: Callable[[dict[str, Any]], None] = lambda _e: None
        self._now = clock
        self._active = 0
        self._ended = -1e9
        self._recent_spoken: list[str] = []  # the last few things said, each kept apart: one long union of words would match almost any command
        self._egress, self._vault, self._log = egress, vault, log
        self._provider, self._address, self._blocked, self._key = provider, address, blocked, key
        self._transport = transport
        self._play_lock = asyncio.Lock()
        self._cache_dir = cache_dir
        self._latency = os.environ.get("JARVIS_FISH_LATENCY", "balanced")  # Fish's faster mode; falls back to "normal" if the model refuses it
        self._http: httpx.AsyncClient | None = None  # one kept-alive connection to Fish Audio: no new TLS handshake per sentence
        self._http_loop: asyncio.AbstractEventLoop | None = None
        self._recent_acks: list[str] = []

    # ------------------------------------------------------------------ settings

    @property
    def available(self) -> bool:
        return bool(self._key())

    @property
    def enabled(self) -> bool:
        return self.available and bool(self._vault.get("voice_on", True)) and not self._blocked()

    def set_enabled(self, on: bool) -> None:
        self._vault.set("voice_on", bool(on))

    @property
    def speaking(self) -> bool:
        """True while a reply is being prepared or played, and for a moment after (the wake word and mic must stay deaf)."""
        return self._active > 0 or self._now() - self._ended < TAIL

    @property
    def _spoken_text(self) -> str:
        return self._recent_spoken[-1] if self._recent_spoken else ""

    @_spoken_text.setter
    def _spoken_text(self, text: str) -> None:
        self._recent_spoken = [text] if text else []

    def is_echo(self, heard: str) -> bool:
        if not self._recent_spoken or not (self._active > 0 or self._now() - self._ended < ECHO_WINDOW):
            return False
        r = self._recent_spoken
        # Each thing said on its own, and the last two together (an acknowledgement, then the answer, can arrive as one heard sentence).
        return any(is_echo_of(heard, u) for u in r) or (len(r) > 1 and is_echo_of(heard, f"{r[-2]} {r[-1]}"))

    @property
    def voice_id(self) -> str | None:
        return os.environ.get("JARVIS_FISH_VOICE") or self._vault.get("fish_voice") or None

    def set_voice(self, voice_id: str | None) -> None:
        if voice_id:
            self._vault.set("fish_voice", voice_id)
        else:
            self._vault.delete("fish_voice")

    def status(self) -> str:
        if not self.available:
            return "off (no Fish Audio key: npm run brain:voice -- key)"
        return ("on" if self._vault.get("voice_on", True) else "muted") + f", voice {self.voice_id or 'default'}"

    def _client(self, timeout: float = 60) -> httpx.AsyncClient:
        self._egress.allow(HOST)
        if self._transport is not None:
            return httpx.AsyncClient(transport=self._transport, timeout=timeout)
        return self._egress.client(timeout=timeout)

    def _shared(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._http is None or self._http_loop is not loop:
            self._http, self._http_loop = self._client(60), loop
        return self._http

    def _cache_file(self, text: str) -> Path:
        d = self._cache_dir or (data_dir() / "speechcache")
        d.mkdir(parents=True, exist_ok=True)
        return d / (hashlib.sha256(f"{self.voice_id}|{FREE_MODEL}|{text}".encode()).hexdigest()[:32] + ".mp3")

    def ack_phrases(self) -> list[str]:
        return [a.format(a=self._address()) for a in ACKS]

    def pick_ack(self) -> str:
        """One of the saved lines, never the same as the last two used, so it does not sound repetitive."""
        phrases = self.ack_phrases()
        options = [p for p in phrases if p not in self._recent_acks] or phrases
        choice = random.choice(options)
        self._recent_acks = (self._recent_acks + [choice])[-2:]
        return choice

    async def prewarm(self) -> None:
        """Synthesise the acknowledgement phrases ahead of time (and open the connection), so the first "right away" is instant."""
        if not self.enabled:
            return
        try:
            for phrase in self.ack_phrases():
                await self.synth(phrase, cache=True)
        except Exception as e:
            self._log.record("voice.prewarm_failed", error=str(e)[:120])

    # ------------------------------------------------------------------ text -> speech

    async def spoken(self, text: str) -> str:
        """The words to say: cleaned, and reworded by the model only when long or dense. Never adds claims."""
        t = clean_for_speech(text)
        if not t:
            return ""
        if len(t) <= SHORT and not re.search(r"\d{7,}|[{}\[\]<>|]", t):  # a year or a time is fine to say; only long number strings are reworded
            return t
        prov = self._provider()
        if prov is not None:
            try:
                turn = await prov.chat(SPEAK_SYSTEM.format(address=self._address()), [{"role": "user", "content": t[:2500]}], [])
                out = clean_for_speech(turn.text)
                if out:
                    return out[:MAX_SPOKEN]
            except Exception as e:
                self._log.record("voice.rewrite_failed", error=str(e)[:120])
        return trim_sentences(t)

    async def synth(self, text: str, *, cache: bool = False) -> bytes:
        """MP3 for `text`. `cache=True` is only for fixed phrases (acknowledgements, greetings): replayed from disk, never for replies."""
        key = self._key()
        if not key:
            raise RuntimeError("no Fish Audio key stored (npm run brain:voice -- key)")
        text = text[:MAX_SPOKEN]
        cached = self._cache_file(text) if cache else None
        if cached is not None and cached.exists() and cached.stat().st_size > 0:
            return cached.read_bytes()
        body: dict[str, Any] = {"text": text, "format": "mp3", "mp3_bitrate": 128, "latency": self._latency, "normalize": True}
        if self.voice_id:
            body["reference_id"] = self.voice_id
        headers = {"Authorization": f"Bearer {key}", "model": FREE_MODEL}
        r = await self._shared().post(f"https://{HOST}/v1/tts", json=body, headers=headers)
        if r.status_code in (400, 422) and self._latency != "normal":
            self._latency = "normal"  # this model does not take the faster mode: remember, and retry once
            body["latency"] = "normal"
            r = await self._shared().post(f"https://{HOST}/v1/tts", json=body, headers=headers)
        if r.status_code == 200 and r.content:
            if cached is not None:
                cached.write_bytes(r.content)
            return r.content
        why = {401: "the key was rejected", 402: "that voice or model needs paid credit", 429: "too many requests at once", 503: "Fish Audio is overloaded"}.get(r.status_code, f"HTTP {r.status_code}")
        try:
            why += f" ({r.json().get('message', '')[:100]})"
        except Exception:
            pass
        raise RuntimeError(f"Fish Audio: {why}")

    async def to_ogg(self, mp3: bytes) -> bytes:
        ff = _ffmpeg()
        if ff is None:
            raise RuntimeError("ffmpeg is not installed (brew install ffmpeg)")
        p = await asyncio.create_subprocess_exec(ff, "-v", "error", "-i", "pipe:0", "-c:a", "libopus", "-b:a", "32k", "-f", "ogg", "pipe:1", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await p.communicate(mp3)
        if p.returncode != 0 or not out:
            raise RuntimeError(f"ffmpeg could not convert the audio: {err.decode()[:120]}")
        return out

    # ------------------------------------------------------------------ outputs

    def hold(self) -> None:
        """Keep "speaking" on across the gap between an acknowledgement and the answer that follows it, so the screen app's microphone
        never comes back on in between. Every hold() is paired with a release()."""
        self._active += 1
        if self._active == 1:
            self.emit({"type": "speaking", "on": True})

    def release(self) -> None:
        self._active = max(0, self._active - 1)
        self._ended = self._now()
        if self._active == 0:
            self.emit({"type": "speaking", "on": False})

    def _remember(self, words: str) -> None:
        """What was just said, for the echo guard. Several pieces in a row (acknowledgement, then the answer) all count."""
        recent = self._active > 0 or self._now() - self._ended < ECHO_WINDOW
        self._recent_spoken = ([*self._recent_spoken, words] if recent else [words])[-4:]

    async def speak_here(self, text: str, *, fixed: bool = False) -> bool:
        """Say it on this Mac's speakers. Returns False (and logs why) when it did not play.
        Always announces start and end, so the screen app never waits on a voice that is not coming.
        `fixed=True` is for short fixed phrases: no model rewrite, and the audio is cached on disk."""
        self._active += 1
        self.emit({"type": "speaking", "on": True})
        try:
            return await self._speak_here(text, fixed)
        finally:
            self._active -= 1
            self._ended = self._now()
            if self._active == 0:
                self.emit({"type": "speaking", "on": False})

    async def _play(self, mp3: bytes) -> None:
        d = Path(tempfile.mkdtemp(prefix="speech-", dir=data_dir()))
        try:
            f = d / "say.mp3"
            f.write_bytes(mp3)
            p = await asyncio.create_subprocess_exec("afplay", str(f))
            await p.wait()
        finally:
            shutil.rmtree(d, ignore_errors=True)

    async def _speak_here(self, text: str, fixed: bool = False) -> bool:
        if not self.enabled:
            return False
        tasks: list[asyncio.Task[bytes]] = []
        played = 0
        try:
            t0 = self._now()
            words = clean_for_speech(text) if fixed else await self.spoken(text)
            if not words:
                return False
            self._remember(words)
            # Every piece is requested at once; they play in order, so piece two is usually ready before piece one ends.
            tasks = [asyncio.create_task(self.synth(c, cache=fixed)) for c in split_chunks(words)]
            for t in tasks:
                t.add_done_callback(lambda f: f.cancelled() or f.exception())  # an unplayed failure is not an unhandled error
            first = None
            for t in tasks:
                mp3 = await t
                async with self._play_lock:
                    if self._blocked():
                        break
                    if first is None:
                        first = self._now() - t0
                    await self._play(mp3)
                played += 1
            self._log.record("voice.spoke", chars=len(words), pieces=len(tasks), first_audio_ms=int((first or 0) * 1000))
            return played > 0
        except Exception as e:
            self._log.record("voice.failed", error=str(e)[:160])
            return played > 0
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()

    async def voice_note(self, text: str) -> tuple[bytes, str] | None:
        """(OGG/Opus audio, the words spoken) for a Telegram voice note, or None when voice is off or failed."""
        if not self.enabled:
            return None
        try:
            words = await self.spoken(text)
            if not words:
                return None
            return await self.to_ogg(await self.synth(words)), words
        except Exception as e:
            self._log.record("voice.failed", error=str(e)[:160])
            return None

    # ------------------------------------------------------------------ setup helpers

    async def check_key(self, key: str) -> tuple[bool, str]:
        try:
            async with self._client(15) as c:
                r = await c.get(f"https://{HOST}/model", params={"page_size": 1}, headers={"Authorization": f"Bearer {key}"})
        except httpx.HTTPError as e:
            return False, f"could not reach Fish Audio ({type(e).__name__})"
        if r.status_code == 200:
            return True, "ok"
        return False, f"Fish Audio rejected the key (HTTP {r.status_code})"

    async def list_voices(self, query: str = "", language: str = "en", n: int = 10) -> list[dict[str, Any]]:
        key = self._key()
        if not key:
            raise RuntimeError("no Fish Audio key stored")
        params: dict[str, Any] = {"page_size": n, "language": language, "sort_by": "score", "visibility": "public"}
        if query:
            params["title"] = query
        async with self._client(20) as c:
            r = await c.get(f"https://{HOST}/model", params=params, headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        return [{"id": m["_id"], "title": m.get("title", ""), "tags": m.get("tags", [])[:4], "languages": m.get("languages", [])[:3]} for m in r.json().get("items", [])]
