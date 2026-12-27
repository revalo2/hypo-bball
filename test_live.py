"""Checks for the live-gap recorder. Run: venv/bin/python test_live.py

No key and no network: the Polymarket US stream is played by a small server on
this machine, which verifies the handshake signature the way the docs say the
real one does.
"""

import base64
import hashlib
import json
import os
import socket
import sqlite3
import struct
import tempfile
import threading
import time

import arb
import live
import markets
import venues

G = "nba/2026-12-14:BKN@DET"
SLUG = "aec-nba-bkn-det-2026-12-14"


def close(a, b, tol=1e-9):
    assert abs(a - b) <= tol, f"{a} != {b}"


def lad(away, home, qty=100):
    return {"BKN": [(away, qty, "")], "DET": [(home, qty, "")]}


def tracker():
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.executescript(live.SCHEMA)
    t = live.Tracker(db)
    t.add(G, ("BKN", "DET"), 1000.0)
    return t, db


def test_gap_opens_and_closes():
    t, db = tracker()
    t.update(G, "pmus", lad(0.51, 0.50), 1200.0, 1199.9)
    assert not t.open                                # one venue is not a pair
    t.update(G, "kalshi", lad(0.51, 0.50), 1200.1)
    assert not t.open                                # agree: no gap
    t.update(G, "kalshi", lad(0.80, 0.21), 1200.6)   # BKN 0.51 + DET 0.21 = 0.72
    assert list(t.open) == [(G, "pmus", "kalshi")]
    t.update(G, "kalshi", lad(0.80, 0.21), 1201.1)   # unchanged: no new tick
    t.update(G, "pmus", lad(0.79, 0.22), 1202.6, 1202.5)
    assert not t.open
    row = db.execute("SELECT live, opened, opened_by, closed, closed_by FROM gap").fetchall()
    assert row == [(1, 1200.6, "kalshi", 1202.6, "pmus")], row
    assert db.execute("SELECT COUNT(*) FROM tick").fetchone()[0] == 1
    t.finish(1203.0)
    ok, msgs, lag = db.execute("SELECT SUM(ok_s), SUM(pm_msgs), MAX(pm_lag) FROM health").fetchone()
    close(ok, 1.0, 1e-6)
    assert msgs == 2
    close(lag, 0.1, 1e-6)


def test_dead_feeds_do_not_make_gaps():
    t, db = tracker()
    t.update(G, "pmus", lad(0.51, 0.50), 1200.0)
    t.update(G, "kalshi", lad(0.80, 0.21), 1200.1)
    t.lose("pmus", 1200.5, "dropped")                # books from a dead stream are not prices
    assert not t.open
    assert db.execute("SELECT closed, closed_by FROM gap").fetchall() == [(1200.5, "feed")]
    t.update(G, "kalshi", lad(0.80, 0.21), 1200.6)
    assert not t.open
    # A Kalshi book that stopped refreshing is not a price either ...
    t.update(G, "pmus", lad(0.51, 0.50), 1200.6 + live.KALSHI_STALE + 1)
    assert not t.open
    # ... nor is a stream that went silent without closing.
    now = 1300.0
    t.update(G, "pmus", lad(0.51, 0.50), now)
    t.update(G, "kalshi", lad(0.80, 0.21), now + live.PMUS_SILENT + 1)
    assert not t.open


def test_halted_market_cannot_be_bought():
    book = {"state": "MARKET_STATE_OPEN",
            "offers": [{"px": {"value": "0.56"}, "qty": "5"}, {"px": {"value": "0.55"}, "qty": "2"}],
            "bids": [{"px": {"value": "0.53"}, "qty": "7"}]}
    l = venues.pmus_ladders(book, SLUG, "DET", "BKN")
    assert [x[0] for x in l["DET"]] == [0.55, 0.56]
    assert [x[:2] for x in l["BKN"]] == [(0.47, 7.0)]
    book["state"] = "MARKET_STATE_HALTED"
    assert venues.pmus_ladders(book, SLUG, "DET", "BKN") == {"DET": [], "BKN": []}


def test_repricing_and_delay():
    # Open at 10s; shrinks at 11.5s; gone at 14s.
    ticks = [(10.0, [[0.50, 100]], [[0.40, 100]]), (11.5, [[0.50, 100]], [[0.47, 100]])]
    cheap = live.episodes(ticks, 14.0, 0.0, 0.0)
    assert len(cheap) == 1 and cheap[0]["end"] == 14.0
    close(live.left_after(cheap[0], 0.0)[3], 10.0, 1e-6)
    close(live.left_after(cheap[0], 1.0)[3], 10.0, 1e-6)
    close(live.left_after(cheap[0], 2.0)[3], 3.0, 1e-6)
    assert live.left_after(cheap[0], 4.0) is None
    # At real fees the 3c stretch no longer clears, so the gap is shorter.
    dear = live.episodes(ticks, 14.0, 0.07, 0.0695)
    assert len(dear) == 1 and dear[0]["end"] == 11.5
    # Tracking fees must be the lowest, or the analysis would miss gaps.
    assert live.TRACK["pmus"] <= arb.THETA["pmus"] and live.TRACK["kalshi"] <= arb.THETA["kalshi"]


def test_epoch():
    close(markets._epoch("1970-01-01T00:01:40.769921145Z"), 100.769921, 1e-6)
    close(markets._epoch("1970-01-01T00:01:40Z"), 100.0)
    assert markets._epoch(None) is None


# ------------------------------------------- the stream, against a fake server

def frame(payload, op=1, fin=True):
    n = len(payload)
    head = bytes([(0x80 if fin else 0) | op])
    head += bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n)
    return head + payload


def book_msg(long_ask, long_bid, state="MARKET_STATE_OPEN"):
    return json.dumps({"requestId": "books-0", "marketData": {
        "marketSlug": SLUG, "state": state,
        "offers": [{"px": {"value": str(long_ask)}, "qty": "100"}],
        "bids": [{"px": {"value": str(long_bid)}, "qty": "100"}]}}).encode()


class FakePmus(threading.Thread):
    """Accepts connections one at a time and runs `script(conn, n)` on each."""

    def __init__(self, public_key, script):
        super().__init__(daemon=True)
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.url = f"ws://127.0.0.1:{self.srv.getsockname()[1]}/v1/ws/markets"
        self.public_key, self.script = public_key, script
        self.subs, self.n = [], 0

    def run(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            req = b""
            while b"\r\n\r\n" not in req:
                req += conn.recv(4096)
            lines = req.decode().split("\r\n")
            h = {k.lower(): v for k, v in (l.split(": ", 1) for l in lines[1:] if ": " in l)}
            path = lines[0].split()[1]
            try:
                self.public_key.verify(base64.b64decode(h["x-pm-signature"]),
                                       f"{h['x-pm-timestamp']}GET{path}".encode())
                assert abs(int(h["x-pm-timestamp"]) / 1000 - time.time()) < 30
            except Exception:
                conn.sendall(b"HTTP/1.1 401 Unauthorized\r\n\r\n")
                conn.close()
                continue
            acc = base64.b64encode(hashlib.sha1(
                (h["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            # The first frame travels with the handshake, as real servers may do.
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                         b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + acc + b"\r\n\r\n"
                         + frame(b'{"heartbeat": {}}'))
            self.n += 1
            try:
                self.subs.append(self.read(conn))
                self.script(conn, self.n)
            except OSError:
                pass
            conn.close()

    @staticmethod
    def read(conn):
        def exact(n):
            b = b""
            while len(b) < n:
                b += conn.recv(n - len(b))
            return b
        n = exact(2)[1] & 0x7F
        if n == 126:
            n = struct.unpack(">H", exact(2))[0]
        mask = exact(4)
        return json.loads(bytes(c ^ mask[i % 4] for i, c in enumerate(exact(n))))


def new_key():
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric import ed25519
    k = ed25519.Ed25519PrivateKey.generate()
    raw = k.private_bytes(s.Encoding.Raw, s.PrivateFormat.Raw, s.NoEncryption())
    # Docs: the secret is base64 of more than the 32-byte seed.
    return k.public_key(), base64.b64encode(raw + b"x" * 32).decode()


def pair():
    return markets.Pair("nba", "two", "2026-12-14", ("BKN", "DET"), 1000.0,
                        {"BKN": "T-BKN", "DET": "T-DET"}, SLUG, "DET", "BKN = DET", 1.0)


def test_record_end_to_end():
    """Full recording: a gap that closes on price, then one cut by a dropped
    connection, then a reconnect that carries on."""
    pub, secret = new_key()
    done = threading.Event()

    def script(conn, n):
        conn.sendall(frame(book_msg(0.51, 0.49)))           # fair: Kalshi says 0.50/0.51
        time.sleep(0.8)
        gap = book_msg(0.31, 0.29)                          # DET far too cheap here
        conn.sendall(frame(gap[:40], fin=False) + frame(b"hb", op=9)   # split, ping between
                     + frame(gap[40:], op=0))
        time.sleep(1.2)
        if n == 1:
            conn.sendall(frame(book_msg(0.51, 0.49)))       # closes on price
            time.sleep(0.6)
            conn.sendall(frame(gap))
            time.sleep(0.6)                                 # then the connection drops
        else:
            conn.sendall(frame(book_msg(0.31, 0.29, "MARKET_STATE_HALTED")))
            done.wait(10)

    srv = FakePmus(pub, script)
    srv.start()
    kbook = {"yes_dollars": [["0.4900", "500"]], "no_dollars": [["0.4900", "500"]]}
    saved = markets.discover, venues.kalshi_books
    markets.discover = lambda now, ahead, failed=None: [pair()]
    venues.kalshi_books = lambda tickers: {t: kbook for t in tickers}
    path = os.path.join(tempfile.mkdtemp(), "live.db")
    try:
        status = live.record(path, 7.5 / 60, "kid", secret, srv.url)
    finally:
        markets.discover, venues.kalshi_books = saved
        done.set()
        srv.srv.close()
    assert status == "time" and srv.n == 2, (status, srv.n)
    sub = srv.subs[0]["subscribe"]
    assert sub["marketSlugs"] == [SLUG] and sub["subscriptionType"] == "SUBSCRIPTION_TYPE_MARKET_DATA"
    rows = sqlite3.connect(path).execute(
        "SELECT venue_a, venue_b, closed - opened, closed_by FROM gap ORDER BY id").fetchall()
    assert [(r[0], r[1], r[3]) for r in rows] == [
        ("kalshi", "pmus", "pmus"), ("kalshi", "pmus", "feed"), ("kalshi", "pmus", "pmus")], rows
    for r, want in zip(rows, (1.2, 0.6, 1.2)):
        close(r[2], want, 0.3)
    live.analyze([path])


def test_roster_adds_and_drops():
    t, db = tracker()
    t.drop(G, 0.0)
    s = live.PmusStream(t, "kid", "")
    ro = live.Roster(t, s)
    saved = markets.discover
    try:
        markets.discover = lambda now, ahead, failed=None: [pair()]
        assert ro.refresh() == (1, 0) and list(s.pairs) == [SLUG] and G in t.sides
        def outage(now, ahead, failed=None):
            failed.add("nba")
            return []
        markets.discover = outage                    # Kalshi down is not "game over"
        assert ro.refresh() == (0, 0) and ro.pairs
        t.update(G, "pmus", lad(0.51, 0.50), 1200.0)
        t.update(G, "kalshi", lad(0.80, 0.21), 1200.1)
        assert t.open
        markets.discover = lambda now, ahead, failed=None: []
        assert ro.refresh() == (0, 1) and not ro.pairs and not s.pairs and not t.open
        t.update(G, "kalshi", lad(0.80, 0.21), 1200.6)   # a late answer is ignored
        assert not t.open
    finally:
        markets.discover = saved
    assert db.execute("SELECT closed_by FROM gap").fetchall() == [("over",)]


def test_bad_key_is_fatal():
    pub, _ = new_key()
    _, other = new_key()
    srv = FakePmus(pub, lambda conn, n: None)
    srv.start()
    t, _ = tracker()
    s = live.PmusStream(t, "kid", other, srv.url)
    s.follow([pair()])
    s.start()
    s.join(5)
    srv.srv.close()
    assert not s.is_alive() and "refused the key" in s.fatal, s.fatal


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            n += 1
    print(f"{n} passed")
