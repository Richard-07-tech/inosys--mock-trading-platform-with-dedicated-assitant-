"""
tests/manual_live_test.py – Manual CLI script to test live streaming.

Usage (after `pip install -r requirements.txt` and setting .env):

    # Stream a WAV file (simulates microphone):
    python tests/manual_live_test.py --file path/to/audio.wav --language en

    # Or stream silence for 10 seconds to verify the WebSocket pipeline:
    python tests/manual_live_test.py --silence --duration 10

This connects to your running server at http://localhost:8000.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import struct
import sys
import time
import wave
from pathlib import Path


async def stream_file(ws_url: str, wav_path: Path, chunk_ms: int = 100) -> None:
    """Stream a WAV file to the live WebSocket endpoint."""
    import websockets

    with wave.open(str(wav_path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        print(f"WAV: {framerate}Hz, {channels}ch, {sampwidth*8}bit")

        frames_per_chunk = int(framerate * chunk_ms / 1000)

        print(f"Connecting to {ws_url}")
        async with websockets.connect(ws_url) as ws:
            print("Connected – streaming…")

            async def receive():
                async for msg in ws:
                    ev = json.loads(msg)
                    t = ev.get("type", "")
                    if t == "interim":
                        sys.stdout.write(f"\r  [interim] {ev.get('transcript',''):<80}")
                        sys.stdout.flush()
                    elif t == "final":
                        print(f"\n✓ [final]   {ev.get('transcript','')}")
                    elif t == "error":
                        print(f"\n⚠ ERROR: {ev.get('message','')}")
                    elif t == "utterance_end":
                        print("  [utterance_end]")

            recv_task = asyncio.create_task(receive())

            while True:
                chunk = wf.readframes(frames_per_chunk)
                if not chunk:
                    break
                await ws.send(chunk)
                await asyncio.sleep(chunk_ms / 1000)

            await asyncio.sleep(2)  # let final results come in
            recv_task.cancel()
            print("\nDone.")


async def stream_silence(ws_url: str, duration_s: int, sample_rate: int = 16000) -> None:
    """Send silence to test the WebSocket connection."""
    import websockets

    chunk_size = sample_rate * 2 // 10  # 100ms of linear16 silence
    total_chunks = duration_s * 10

    print(f"Connecting to {ws_url}")
    async with websockets.connect(ws_url) as ws:
        print(f"Connected – streaming {duration_s}s of silence…")

        async def receive():
            async for msg in ws:
                ev = json.loads(msg)
                print(f"  event: {ev}")

        recv_task = asyncio.create_task(receive())
        for _ in range(total_chunks):
            await ws.send(b"\x00" * chunk_size)
            await asyncio.sleep(0.1)

        await asyncio.sleep(2)
        recv_task.cancel()
        print("Done.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Manual live streaming test")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument("--language", default="en")
    parser.add_argument("--file", help="Path to WAV file to stream")
    parser.add_argument("--silence", action="store_true", help="Stream silence instead")
    parser.add_argument("--duration", default=10, type=int, help="Silence duration (s)")
    args = parser.parse_args()

    ws_url = (
        f"ws://{args.host}:{args.port}/ws/live"
        f"?language={args.language}&encoding=linear16&sample_rate=16000"
    )

    if args.file:
        asyncio.run(stream_file(ws_url, Path(args.file)))
    elif args.silence:
        asyncio.run(stream_silence(ws_url, args.duration))
    else:
        parser.print_help()
        print("\nProvide --file <wav> or --silence")


if __name__ == "__main__":
    main()
