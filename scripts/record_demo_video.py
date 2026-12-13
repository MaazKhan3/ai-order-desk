"""Record a studio-clean 1080p narrated demo video (MP4 + SRT) synced to REVENUE_PLAYBOOK.md.

Usage:
    uv run python scripts/record_demo_video.py
    uv run python scripts/record_demo_video.py --slug thames-catering --voice en-GB-RyanNeural --out marketing/thames_90s.mp4
    uv run python scripts/record_demo_video.py --url https://ai-order-desk-production.up.railway.app --slug midwest-pack
"""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import edge_tts
import httpx
import imageio_ffmpeg
from playwright.sync_api import Locator, Page, sync_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_VOICE = "en-US-AndrewMultilingualNeural"
VIEWPORT_W = 1920
VIEWPORT_H = 1080


@dataclass
class Scene:
    key: str
    title: str
    narration: str
    wav_path: Path | None = None
    duration_s: float = 0.0
    start_s: float = 0.0
    end_s: float = 0.0


def build_scenes(slug: str) -> list[Scene]:
    """Return the exact 5-scene spoken script from REVENUE_PLAYBOOK.md."""
    if slug == "midwest-pack":
        scene3_text = (
            "Here is the part operations managers care about most: we never let AI guess silently. "
            "Line 4 has a one-digit buyer typo — PKG-TAPE-4-KRF instead of 3-KRF. "
            "Our deterministic code checks catch the near-miss, flag it red, and hard-lock export "
            "so a wrong SKU can never slip into your warehouse. "
            "Your CSR clicks once to confirm PKG-TAPE-3-KRF, it saves that customer cross-reference "
            "permanently for next time, and export unlocks."
        )
    else:
        scene3_text = (
            "Here is the part operations managers care about most: we never let AI guess silently. "
            "Line 4 has a one-digit buyer part-number typo. "
            "Our deterministic code checks catch the near-miss, flag it red, and hard-lock export "
            "so a wrong SKU can never slip into your warehouse. "
            "Your CSR clicks once to confirm the right SKU, it saves that customer cross-reference "
            "permanently for next time, and export unlocks."
        )

    return [
        Scene(
            key="hook",
            title="Hook & Privacy Banner",
            narration=(
                "Quick 90-second walkthrough for your order desk. "
                "Most wholesale distributors I talk to spend 8 to 15 minutes per emailed PO "
                "re-keying PDFs and translating buyer part numbers into their own SKUs. "
                "I pre-loaded a live distributor catalog here — no logins, and uploads auto-delete in 24 hours."
            ),
        ),
        Scene(
            key="extract",
            title="Live Extraction & Line Highlight Pulse",
            narration=(
                "Watch what happens when a messy customer PO drops in. "
                "In a few seconds, it reads the header, matches every line to your internal SKU, "
                "and links every single field back to the exact spot on the original PDF — "
                "click any line and the source pulses on the left so your rep never hunts through pages."
            ),
        ),
        Scene(
            key="guardrail",
            title="Zero-Silent-Error Guardrail & Click-to-Confirm",
            narration=scene3_text,
        ),
        Scene(
            key="export",
            title="1-Click ERP Export & Zero Logins",
            narration=(
                "One click downloads a pre-validated QuickBooks Online CSV, Xero draft invoice CSV, "
                "or Generic Sales Order Excel file — zero ERP logins required on Day 1. "
                "Your CSR stays 100% in control and just clicks import."
            ),
        ),
        Scene(
            key="roi",
            title="ROI Calculator & Free 20-PO Test CTA",
            narration=(
                "At 300 POs a month, that replaces over $1,800 in manual labor and error rework for $499 a month flat, "
                "month-to-month. If you want to test it on your real orders, send me 20 recent POs and "
                "your item list — I'll send back a line-by-line accuracy report in 48 hours at zero cost."
            ),
        ),
    ]


# --- Step 1: Audio-First Generation & Exact Duration Measurement ---

async def _synthesize_scene_mp3(text: str, voice: str, rate: str, mp3_path: Path) -> None:
    last_exc: Exception | None = None
    for attempt in range(4):
        try:
            comm = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            await comm.save(str(mp3_path))
            if mp3_path.exists() and mp3_path.stat().st_size > 1000:
                return
        except Exception as exc:
            last_exc = exc
            if attempt < 3:
                await asyncio.sleep(1.2 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def _mp3_to_wav_and_duration(ffmpeg_exe: str, mp3_path: Path, wav_path: Path) -> float:
    subprocess.run(
        [
            ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(mp3_path),
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
            str(wav_path),
        ],
        check=True,
    )
    with wave.open(str(wav_path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


def generate_audio_timeline(
    scenes: list[Scene],
    voice: str,
    rate: str,
    buffer_s: float,
    tmp_dir: Path,
    ffmpeg_exe: str,
) -> tuple[Path, float]:
    """Generate 5 scene MP3s first, measure exact durations, and build one gap-synced master WAV."""
    cursor = 0.25  # brief 0.25s visual breath before voice begins
    sample_rate = 48000
    channels = 2
    sampwidth = 2

    def _silence_bytes(seconds: float) -> bytes:
        n_frames = max(0, int(round(seconds * sample_rate)))
        return b"\x00" * (n_frames * channels * sampwidth)

    master_wav = tmp_dir / "master_narration.wav"
    chunks: list[bytes] = [_silence_bytes(cursor)]

    for idx, sc in enumerate(scenes, start=1):
        mp3_path = tmp_dir / f"scene_{idx}_{sc.key}.mp3"
        wav_path = tmp_dir / f"scene_{idx}_{sc.key}.wav"
        asyncio.run(_synthesize_scene_mp3(sc.narration, voice=voice, rate=rate, mp3_path=mp3_path))
        time.sleep(0.35)
        dur = _mp3_to_wav_and_duration(ffmpeg_exe, mp3_path, wav_path)
        sc.wav_path = wav_path
        sc.duration_s = dur
        sc.start_s = cursor
        sc.end_s = cursor + dur
        with wave.open(str(wav_path), "rb") as wf:
            chunks.append(wf.readframes(wf.getnframes()))
        cursor = sc.end_s
        if idx < len(scenes):
            chunks.append(_silence_bytes(buffer_s))
            cursor += buffer_s

    tail_pad = 0.75
    chunks.append(_silence_bytes(tail_pad))
    total_audio_s = cursor + tail_pad

    with wave.open(str(master_wav), "wb") as out_wf:
        out_wf.setnchannels(channels)
        out_wf.setsampwidth(sampwidth)
        out_wf.setframerate(sample_rate)
        out_wf.writeframes(b"".join(chunks))

    return master_wav, total_audio_s


# --- Step 2: SRT Subtitle Generation ---

def _fmt_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hrs, rem = divmod(ms_total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def write_srt(scenes: list[Scene], srt_path: Path) -> None:
    """Write sentence-level SRT subtitles aligned to each scene's exact audio window."""
    blocks: list[str] = []
    cue_idx = 1
    for sc in scenes:
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", sc.narration.strip()) if s.strip()]
        total_chars = max(1, sum(len(s) for s in sentences))
        t_cur = sc.start_s
        for i, sent in enumerate(sentences):
            frac = len(sent) / total_chars
            t_next = sc.end_s if i == len(sentences) - 1 else t_cur + (sc.duration_s * frac)
            blocks.append(f"{cue_idx}\n{_fmt_srt_time(t_cur)} --> {_fmt_srt_time(t_next)}\n{sent}\n")
            cue_idx += 1
            t_cur = t_next
    srt_path.parent.mkdir(parents=True, exist_ok=True)
    srt_path.write_text("\n".join(blocks), encoding="utf-8")


# --- Step 3: Local Server & XRef Hygiene ---

def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _clear_typo_xref_local(db_path: Path, slug: str) -> int:
    """Ensure PKG-TAPE-4-KRF is not pre-saved in customer_xref so Line #4 triggers RED."""
    if not db_path.exists():
        return 0
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.execute(
            "DELETE FROM customer_xref WHERE demo_slug = ? "
            "AND (UPPER(customer_part_raw) LIKE '%TAPE-4%' OR UPPER(customer_part_norm) LIKE '%TAPE4%')",
            (slug,),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def _warmup_server(base_url: str, slug: str) -> None:
    """Pre-warm ONNX embeddings + sample PDF path before recording so on-camera extraction is ~1s."""
    try:
        httpx.post(f"{base_url}/demo/{slug}/sample/pdf", timeout=45.0)
    except Exception:
        pass


def _start_local_uvicorn(port: int) -> subprocess.Popen[bytes]:
    env = os.environ.copy()
    env["ORDERDESK_ENFORCE_RATE_LIMITS"] = "false"
    env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "orderdesk.app:app",
            "--host", "127.0.0.1", "--port", str(port), "--workers", "1",
        ],
        cwd=str(ROOT_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    base_url = f"http://127.0.0.1:{port}"
    for _ in range(80):
        try:
            r = httpx.get(f"{base_url}/health", timeout=2.0)
            if r.status_code == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.25)
    proc.terminate()
    raise RuntimeError("Local uvicorn server failed to become healthy within 20s.")


# --- Step 4: Visible Cursor Overlay, Smooth Interpolation & Click Ripple ---

CURSOR_INIT_JS = r"""
() => {
  if (document.getElementById('od-demo-cursor')) return;
  const style = document.createElement('style');
  style.id = 'od-demo-cursor-style';
  style.textContent = `
    #od-demo-cursor {
      position: fixed;
      top: 0;
      left: 0;
      width: 28px;
      height: 28px;
      pointer-events: none;
      z-index: 2147483647;
      transform: translate3d(960px, 240px, 0);
      filter: drop-shadow(0 2px 4px rgba(15, 23, 42, 0.45));
      will-change: transform;
    }
    .od-demo-ripple {
      position: fixed;
      width: 14px;
      height: 14px;
      margin-left: -7px;
      margin-top: -7px;
      border-radius: 50%;
      border: 3px solid #2563eb;
      background: rgba(37, 99, 235, 0.22);
      pointer-events: none;
      z-index: 2147483646;
      animation: odDemoRipple 0.55s cubic-bezier(0.16, 1, 0.3, 1) forwards;
    }
    @keyframes odDemoRipple {
      0% { transform: scale(0.4); opacity: 0.95; }
      100% { transform: scale(3.4); opacity: 0; }
    }
  `;
  document.head.appendChild(style);

  const cur = document.createElement('div');
  cur.id = 'od-demo-cursor';
  cur.innerHTML = `
    <svg viewBox="0 0 28 28" width="28" height="28" xmlns="http://www.w3.org/2000/svg">
      <path d="M4 2 L4 23 L9.5 17.8 L14 26 L17.3 24.3 L12.8 16.2 L20.5 16.2 Z"
            fill="#0f172a" stroke="#ffffff" stroke-width="2" stroke-linejoin="round"/>
    </svg>
  `;
  document.body.appendChild(cur);
  window.__odCursorPos = { x: 960, y: 240 };
  window.__odSetCursor = (x, y) => {
    window.__odCursorPos = { x, y };
    cur.style.transform = `translate3d(${x}px, ${y}px, 0)`;
  };
  window.__odRipple = (x, y) => {
    const r = document.createElement('div');
    r.className = 'od-demo-ripple';
    r.style.left = `${x}px`;
    r.style.top = `${y}px`;
    document.body.appendChild(r);
    setTimeout(() => r.remove(), 600);
  };
}
"""


class DemoChoreographer:
    def __init__(self, page: Page, t_origin: float) -> None:
        self.page = page
        self.t_origin = t_origin
        self.x = 960.0
        self.y = 240.0

    def elapsed(self) -> float:
        return time.perf_counter() - self.t_origin

    def sleep_until(self, target_s: float) -> None:
        rem = target_s - self.elapsed()
        if rem > 0.01:
            time.sleep(rem)

    def move_to(self, tx: float, ty: float, duration_s: float = 0.55) -> None:
        sx, sy = self.x, self.y
        steps = max(12, int(duration_s * 50))
        dt = duration_s / steps
        for i in range(1, steps + 1):
            p = i / steps
            # Smooth cubic ease-in-out
            e = 4 * p * p * p if p < 0.5 else 1 - pow(-2 * p + 2, 3) / 2
            nx = sx + (tx - sx) * e
            ny = sy + (ty - sy) * e
            self.page.evaluate("([x, y]) => window.__odSetCursor && window.__odSetCursor(x, y)", [nx, ny])
            self.page.mouse.move(nx, ny)
            time.sleep(dt)
        self.x, self.y = tx, ty

    def _center_of(self, locator: Locator) -> tuple[float, float] | None:
        box = locator.bounding_box()
        if not box:
            return None
        return (box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0)

    def hover_locator(self, locator: Locator, move_s: float = 0.55) -> bool:
        pt = self._center_of(locator)
        if not pt:
            return False
        self.move_to(pt[0], pt[1], duration_s=move_s)
        return True

    def click_locator(self, locator: Locator, move_s: float = 0.55) -> bool:
        pt = self._center_of(locator)
        if not pt:
            return False
        self.move_to(pt[0], pt[1], duration_s=move_s)
        self.page.evaluate("([x, y]) => window.__odRipple && window.__odRipple(x, y)", [pt[0], pt[1]])
        locator.click()
        return True

    def smooth_scroll_to(self, target_y: float, duration_s: float = 0.85) -> None:
        start_y = float(self.page.evaluate("() => window.scrollY"))
        steps = max(16, int(duration_s * 50))
        dt = duration_s / steps
        for i in range(1, steps + 1):
            p = i / steps
            e = 4 * p * p * p if p < 0.5 else 1 - pow(-2 * p + 2, 3) / 2
            ny = start_y + (target_y - start_y) * e
            self.page.evaluate("(y) => window.scrollTo(0, y)", ny)
            time.sleep(dt)

    def scroll_element_into_view(self, locator: Locator, top_offset: int = 120, duration_s: float = 0.8) -> None:
        box = locator.bounding_box()
        if not box:
            return
        cur_y = float(self.page.evaluate("() => window.scrollY"))
        target_y = max(0.0, cur_y + box["y"] - top_offset)
        self.smooth_scroll_to(target_y, duration_s=duration_s)


def record_browser_session(
    demo_url: str,
    scenes: list[Scene],
    total_audio_s: float,
    tmp_dir: Path,
) -> tuple[Path, float]:
    """Run the 1080p choreographed Playwright session synced to the exact scene timings."""
    raw_video_dir = tmp_dir / "pw_video"
    raw_video_dir.mkdir(parents=True, exist_ok=True)
    downloads_dir = tmp_dir / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        t_ctx_start = time.perf_counter()
        context = browser.new_context(
            viewport={"width": VIEWPORT_W, "height": VIEWPORT_H},
            record_video_dir=str(raw_video_dir),
            record_video_size={"width": VIEWPORT_W, "height": VIEWPORT_H},
            accept_downloads=True,
        )
        page = context.new_page()

        # Load page & wait for full paint BEFORE marking 0:00 trim offset (zero white flash)
        page.goto(demo_url, wait_until="networkidle")
        page.wait_for_timeout(400)
        page.evaluate(CURSOR_INIT_JS)
        page.wait_for_timeout(150)

        t_origin = time.perf_counter()
        trim_start_s = t_origin - t_ctx_start
        choreo = DemoChoreographer(page, t_origin=t_origin)

        s1, s2, s3, s4, s5 = scenes

        # --- SCENE 1: Hook (hover company title, catalog subhead, 24h privacy banner) ---
        choreo.sleep_until(s1.start_s + 0.8)
        choreo.hover_locator(page.locator(".od-brand h1").first, move_s=0.75)
        choreo.sleep_until(s1.start_s + s1.duration_s * 0.42)
        choreo.hover_locator(page.locator(".od-sub").first, move_s=0.65)
        choreo.sleep_until(s1.start_s + s1.duration_s * 0.72)
        choreo.hover_locator(page.get_by_test_id("privacy-notice"), move_s=0.7)
        choreo.sleep_until(s2.start_s)

        # --- SCENE 2: Live Extraction + Visual Proof (click Sample PDF, point KPI bar, click Line #1) ---
        choreo.click_locator(page.get_by_test_id("sample-btn-pdf"), move_s=0.6)
        page.get_by_test_id("kpi-bar").wait_for(state="visible", timeout=30_000)
        page.locator(".od-pdf-page img").first.wait_for(state="visible", timeout=15_000)
        page.wait_for_timeout(300)

        # Scroll neatly so KPI bar + Export bar + Split PDF/Order view fill the 1080p frame
        choreo.scroll_element_into_view(page.get_by_test_id("kpi-bar"), top_offset=20, duration_s=0.75)
        choreo.hover_locator(page.get_by_test_id("kpi-bar"), move_s=0.65)
        choreo.sleep_until(max(choreo.elapsed() + 0.5, s2.start_s + s2.duration_s * 0.52))

        # Click Line #1 so yellow bounding box pulses on the PDF on the left
        choreo.click_locator(page.get_by_test_id("line-row-1"), move_s=0.65)
        choreo.sleep_until(max(choreo.elapsed() + 0.6, s2.start_s + s2.duration_s * 0.78))
        # Subtle glance over to the pulsing PDF bbox on the left
        first_active = page.locator(".od-bbox-hl.hl-active").first
        if first_active.count() > 0:
            choreo.hover_locator(first_active, move_s=0.6)
        choreo.sleep_until(s3.start_s)

        # --- SCENE 3: Zero-Silent-Error Guardrail + Click-to-Confirm ---
        locked_badge = page.get_by_test_id("export-locked-badge")
        if not locked_badge.is_visible():
            raise RuntimeError(
                "Expected red guardrail ('export-locked-badge') to be visible in Scene 3, "
                "but export was already unlocked (check customer_xref cleanup)."
            )
        choreo.hover_locator(locked_badge, move_s=0.65)
        choreo.sleep_until(max(choreo.elapsed() + 0.5, s3.start_s + s3.duration_s * 0.22))

        # Scroll smoothly to Line #4 red drawer
        red_drawer = page.locator('[data-testid^="red-drawer-"]').first
        if red_drawer.count() > 0 and red_drawer.is_visible():
            choreo.scroll_element_into_view(page.get_by_test_id("line-row-4"), top_offset=180, duration_s=0.8)
            reason_pill = red_drawer.locator(".od-reason-list .pill").first
            if reason_pill.count() > 0:
                choreo.hover_locator(reason_pill, move_s=0.65)

        # Keep the red SKU_CODE_NEAR_MISS drawer open through "...never slip into your warehouse."
        # Trigger the Select & Save XRef click right as narration says "Your CSR clicks once to confirm".
        cue_phrase = "Your CSR clicks once"
        cue_idx = s3.narration.find(cue_phrase)
        click_frac = (cue_idx / len(s3.narration)) if cue_idx > 0 else 0.70
        click_at_s = s3.start_s + s3.duration_s * click_frac

        confirm_btn = page.locator('[data-testid^="confirm-sugg-"]').first
        if confirm_btn.count() > 0 and confirm_btn.is_visible():
            # Arrive at the button right before the spoken cue, then click right on cue
            choreo.sleep_until(max(choreo.elapsed() + 0.3, click_at_s - 0.75))
            choreo.hover_locator(confirm_btn, move_s=0.65)
            choreo.sleep_until(click_at_s)
            choreo.click_locator(confirm_btn, move_s=0.12)
            page.get_by_test_id("export-unlocked-badge").wait_for(state="visible", timeout=15_000)
            page.wait_for_timeout(250)
            choreo.scroll_element_into_view(page.get_by_test_id("confirm-toast"), top_offset=20, duration_s=0.75)
            choreo.hover_locator(page.get_by_test_id("export-unlocked-badge"), move_s=0.55)
        choreo.sleep_until(s4.start_s)

        # --- SCENE 4: 1-Click ERP Export + Zero Logins ---
        qbo_btn = page.get_by_test_id("export-qbo")
        xero_btn = page.get_by_test_id("export-xero")
        xlsx_btn = page.get_by_test_id("export-xlsx")
        if qbo_btn.is_visible():
            with page.expect_download(timeout=15_000) as dl_info:
                choreo.click_locator(qbo_btn, move_s=0.6)
            dl = dl_info.value
            dl.save_as(str(downloads_dir / dl.suggested_filename))
        choreo.sleep_until(max(choreo.elapsed() + 0.5, s4.start_s + s4.duration_s * 0.42))
        if xero_btn.is_visible():
            choreo.hover_locator(xero_btn, move_s=0.65)
        choreo.sleep_until(max(choreo.elapsed() + 0.5, s4.start_s + s4.duration_s * 0.72))
        if xlsx_btn.is_visible():
            choreo.hover_locator(xlsx_btn, move_s=0.65)
        choreo.sleep_until(s5.start_s)

        # --- SCENE 5: ROI Calculator + Free 20-PO Test CTA ---
        roi_card = page.locator(".od-roi-card").first
        choreo.scroll_element_into_view(roi_card, top_offset=80, duration_s=0.95)
        choreo.sleep_until(max(choreo.elapsed() + 0.5, s5.start_s + s5.duration_s * 0.35))
        net_gain = page.get_by_test_id("roi-net-gain")
        if net_gain.is_visible():
            choreo.hover_locator(net_gain, move_s=0.7)
        choreo.sleep_until(max(choreo.elapsed() + 0.5, s5.start_s + s5.duration_s * 0.68))
        cta_btn = roi_card.locator("a, button").filter(has_text="Start Free 20-PO").first
        if cta_btn.count() > 0 and cta_btn.is_visible():
            choreo.hover_locator(cta_btn, move_s=0.7)

        # Hold cleanly past end of narration so WebM never ends before master audio
        choreo.sleep_until(total_audio_s + 2.5)

        video_path = Path(page.video.path())
        context.close()
        browser.close()

    return video_path, trim_start_s


# --- Step 5: FFmpeg Loudnorm + Universal H.264/AAC Mux ---

def mux_final_mp4(
    ffmpeg_exe: str,
    raw_webm: Path,
    master_wav: Path,
    trim_start_s: float,
    out_mp4: Path,
) -> float:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "warning",
        "-ss", f"{trim_start_s:.3f}",
        "-i", str(raw_webm),
        "-i", str(master_wav),
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-vf", f"scale={VIEWPORT_W}:{VIEWPORT_H}:flags=lanczos,fps=30,tpad=stop_mode=clone:stop_duration=4",
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-crf", "18",
        "-preset", "medium",
        "-movflags", "+faststart",
        "-c:a", "aac",
        "-b:a", "192k",
        "-shortest",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)

    # Probe exact output duration via ffmpeg stderr
    probe = subprocess.run(
        [ffmpeg_exe, "-hide_banner", "-i", str(out_mp4)],
        capture_output=True,
        text=True,
    )
    m = re.search(r"Duration:\s+(\d+):(\d+):(\d+\.\d+)", probe.stderr)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return 0.0


def main() -> None:
    parser = argparse.ArgumentParser(description="Record 1080p narrated AI Order Desk demo video.")
    parser.add_argument("--slug", default="midwest-pack", help="Demo slug to record (default: midwest-pack)")
    parser.add_argument("--voice", default=DEFAULT_VOICE, help=f"edge-tts voice (default: {DEFAULT_VOICE})")
    parser.add_argument("--url", default=None, help="Optional live base URL (e.g. https://ai-order-desk-production.up.railway.app)")
    parser.add_argument("--out", default="marketing/demo_90s.mp4", help="Output MP4 path (default: marketing/demo_90s.mp4)")
    parser.add_argument("--rate", default="+10%", help="Optional edge-tts speaking rate (default: +10%%)")
    parser.add_argument("--buffer", type=float, default=0.4, help="Silence buffer between scenes in seconds (default: 0.4)")
    args = parser.parse_args()

    out_mp4 = Path(args.out)
    if not out_mp4.is_absolute():
        out_mp4 = ROOT_DIR / out_mp4
    out_srt = out_mp4.with_suffix(".srt")
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    scenes = build_scenes(args.slug)

    local_proc: subprocess.Popen[bytes] | None = None
    local_db = ROOT_DIR / "data" / "orderdesk.db"

    with tempfile.TemporaryDirectory(prefix="orderdesk_video_") as tmp_str:
        tmp_dir = Path(tmp_str)

        print(f"[1/4] Synthesizing 5 scene narrations ({args.voice})...")
        master_wav, total_audio_s = generate_audio_timeline(
            scenes=scenes,
            voice=args.voice,
            rate=args.rate,
            buffer_s=args.buffer,
            tmp_dir=tmp_dir,
            ffmpeg_exe=ffmpeg_exe,
        )
        for i, sc in enumerate(scenes, start=1):
            print(f"      Scene {i} ({sc.key}): {sc.start_s:5.2f}s -> {sc.end_s:5.2f}s ({sc.duration_s:.2f}s)")
        print(f"      Master audio duration: {total_audio_s:.2f}s")

        write_srt(scenes, out_srt)
        print(f"      Wrote subtitles: {out_srt}")

        try:
            if args.url:
                base_url = args.url.rstrip("/")
                print(f"[2/4] Targeting live URL: {base_url}/demo/{args.slug}", flush=True)
            else:
                deleted = _clear_typo_xref_local(local_db, args.slug)
                port = _free_port()
                print(
                    f"[2/4] Starting local uvicorn on 127.0.0.1:{port} "
                    f"(cleared {deleted} pre-saved typo XRef row(s))...",
                    flush=True,
                )
                local_proc = _start_local_uvicorn(port)
                base_url = f"http://127.0.0.1:{port}"
                print("      Warming ONNX embedding model before recording...", flush=True)
                _warmup_server(base_url, args.slug)

            demo_url = f"{base_url}/demo/{args.slug}"
            print(f"[3/4] Recording 1920x1080 Chromium session at {demo_url}...", flush=True)
            raw_webm, trim_start_s = record_browser_session(
                demo_url=demo_url,
                scenes=scenes,
                total_audio_s=total_audio_s,
                tmp_dir=tmp_dir,
            )
            print(f"      Raw WebM recorded (leading paint trim: {trim_start_s:.2f}s)")
        finally:
            if local_proc is not None:
                local_proc.terminate()
                try:
                    local_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    local_proc.kill()
                # Restore clean DB state so future runs also see the red guardrail
                _clear_typo_xref_local(local_db, args.slug)

        print(f"[4/4] Encoding studio H.264/AAC MP4 with loudnorm -> {out_mp4}...")
        final_dur = mux_final_mp4(
            ffmpeg_exe=ffmpeg_exe,
            raw_webm=raw_webm,
            master_wav=master_wav,
            trim_start_s=trim_start_s,
            out_mp4=out_mp4,
        )

    size_mb = out_mp4.stat().st_size / (1024 * 1024)
    print(f"DONE: {out_mp4} | duration={final_dur:.2f}s | size={size_mb:.2f} MB | srt={out_srt}")


if __name__ == "__main__":
    main()
