"""
OPE-192 test client — stands in for the Wear OS watch app (which doesn't
exist yet) so the FastAPI/WebSocket server can be exercised end-to-end.

Records from this Mac's mic (or another machine's, if run elsewhere on the
LAN), streams it to the server as PCM16 chunks, and plays back whatever
audio the server streams in response.

Run ON THE MAC MINI (or any machine on the same LAN) with the venv activated:
    source .venv/bin/activate
    pip install websockets
    python test_client.py
    python test_client.py --host 127.0.0.1 --port 8765
"""

import argparse
import asyncio

import numpy as np
import sounddevice as sd
import websockets

SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = int(SAMPLE_RATE * FRAME_MS / 1000)
RECORD_SECONDS = 5


async def run(host: str, port: int):
    uri = f"ws://{host}:{port}/ws/audio"
    print(f"Connecting to {uri} ...")

    async with websockets.connect(uri, max_size=None) as ws:
        print("Connected.")
        print(f"Recording {RECORD_SECONDS}s from mic in 3... 2... 1...")
        await asyncio.sleep(1)

        audio = sd.rec(int(RECORD_SECONDS * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1, dtype="int16")
        sd.wait()
        print("Recording done, streaming to server...")

        pcm_bytes = audio.tobytes()
        frame_bytes = FRAME_SAMPLES * 2
        for i in range(0, len(pcm_bytes), frame_bytes):
            await ws.send(pcm_bytes[i:i + frame_bytes])
            await asyncio.sleep(FRAME_MS / 1000)  # simulate real-time streaming

        # Send a bit of silence so the server's VAD can detect end-of-speech
        # even if the recording ended mid-utterance.
        silence_frame = (np.zeros(FRAME_SAMPLES, dtype=np.int16)).tobytes()
        for _ in range(60):  # 1.2s of silence
            await ws.send(silence_frame)
            await asyncio.sleep(FRAME_MS / 1000)

        print("Waiting for reply...")
        reply_chunks = []
        while True:
            data = await ws.recv()
            if data == b"":
                break
            reply_chunks.append(data)

        if reply_chunks:
            reply_pcm = b"".join(reply_chunks)
            reply_audio = np.frombuffer(reply_pcm, dtype=np.int16)
            print(f"Received {len(reply_audio) / 24000:.2f}s of reply audio. Playing...")
            sd.play(reply_audio, 24000)
            sd.wait()
        else:
            print("No reply audio received (server may not have detected speech).")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    asyncio.run(run(args.host, args.port))


if __name__ == "__main__":
    main()
