"""VERIFY-LIVE probe for DhanHQ 20-level Market Depth WebSocket (`twentydepth`).

Run during market hours (09:15–15:30 IST) to inspect live binary frames for
near-month NIFTY futures and verify header + 16-byte depth row offsets:
  python scripts/dhan_depth20_probe.py 15
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data.dhan import _secret, nearest_futures  # noqa: E402
from data.dhan_depth20 import DEPTH20_URL, REQ_DEPTH20, decode_depth20_packets  # noqa: E402


def main() -> None:
    import websocket

    dur = float(sys.argv[1]) if len(sys.argv) > 1 else 15.0
    token = _secret("DHAN_ACCESS_TOKEN", ".dhan_token")
    client = _secret("DHAN_CLIENT_ID", ".dhan_client_id")
    if not token or not client:
        print("Missing DHAN_ACCESS_TOKEN / DHAN_CLIENT_ID")
        sys.exit(1)

    fut = nearest_futures("NIFTY", n=1)
    if not fut:
        print("Could not resolve near NIFTY future")
        sys.exit(1)
    sec_id = str(fut[0]["security_id"])
    print(f"Subscribing 20-depth for NIFTY-FUT securityId={sec_id} ({dur:.0f}s)...")

    url = f"{DEPTH20_URL}?token={token}&clientId={client}&authType=2"
    ws = websocket.create_connection(url, timeout=12)
    ws.send(json.dumps({
        "RequestCode": REQ_DEPTH20,
        "InstrumentCount": 1,
        "InstrumentList": [{"ExchangeSegment": "NSE_FNO", "SecurityId": sec_id}],
    }))
    ws.settimeout(1.0)
    end = time.time() + dur
    n_frames = 0
    while time.time() < end:
        try:
            opcode, frame = ws.recv_data()
        except websocket.WebSocketTimeoutException:
            continue
        if opcode == websocket.ABNF.OPCODE_CLOSE:
            break
        if isinstance(frame, (bytes, bytearray)):
            n_frames += 1
            pkts = decode_depth20_packets(bytes(frame))
            if n_frames <= 4:
                print(f"Frame #{n_frames}: len={len(frame)} decoded={len(pkts)} hex[:48]={bytes(frame[:24]).hex()}")
                for p in pkts:
                    top = p.rows[0] if p.rows else None
                    print(f"  side={p.side} code={p.code} rows={len(p.rows)} top={top}")
    ws.close()
    print(f"Done. frames={n_frames}")


if __name__ == "__main__":
    main()
