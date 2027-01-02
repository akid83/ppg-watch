#!/usr/bin/env python3
"""整晚接收 XenonHRV PPG 手錶。資料只存在這台電腦的 ~/ppg-data，不上傳。

  find            找手錶並顯示訊號強度
  record [時數]   錄到指定時數（預設 10）或收到停止訊號
  status          看目前錄得怎麼樣
  report [資料夾] 整理結果（預設最近一次）
"""
import asyncio, json, math, os, signal, statistics as st, struct, sys, time
from collections import deque
from datetime import datetime
from pathlib import Path

DID = int(os.environ.get("PPG_ID", "C3F7")[-3:], 16)
OUT = Path(os.environ.get("PPG_DATA", Path.home() / "ppg-data"))
U = "0000{}-0000-1000-8000-00805f9b34fb".format
ON, OFF = bytes.fromhex("4B595842108000"), bytes.fromhex("4B595842100080")
FS, MFG = 250, 0x9D78


class Frames:
    """外層封包：id(2) 序號(1) 長度(1) did(n) 內容"""
    def __init__(s): s.last = None

    def decode(s, d):
        if len(d) < 5: return None
        n, l = d[3] >> 5, d[3] & 31
        if n > 3 or not l or len(d) < 4 + n + l: return None
        lost = False
        if s.last is not None:
            if (d[2] - s.last) & 255 != 1:
                if (s.last - d[2]) & 255 < 12: return None
                lost = True
        s.last = d[2]
        return lost, d[4 + n:4 + n + l]


class Stream:
    """內層資料流：文字標籤、標頭、16-bit 多聲道樣本"""
    def __init__(s, cb, tag):
        s.cb, s.tag, s.pat, s.sync, s.bits = cb, tag, None, False, 12
        s.hn = s.hi = s.n = s.n0 = s.len = s.ci = s.c = s.pi = s.t = s.cs = 0
        s.ch, s.div, s.odd, s.s, s.b, s.q, s.hd = 1, [1] * 32, False, "", [], [], []

    def resync(s):
        if s.pat and s.bits == 12: s.sync, s.q = True, []

    def feed(s, c):
        if s.sync:
            s.q.append(c)
            if len(s.q) > len(s.pat): s.q.pop(0)
            if s.q == s.pat:
                s.sync = s.odd = False
                s.hn = s.hi = s.n = s.c = s.pi = 0
                s.n0, s.cs, s.s, s.b = s.pn, s.pc, "", []
            return
        b = s.b; b.append(c)
        if len(b) > 5: b.pop(0)
        if len(b) == 5 and b[0] == 0x53 and b[1] == 0x54 and b[2] == 0x3D and b[4] in (13, 32, 44):
            s.hn = s.n0 = s.cs = 0; s.s = "".join(map(chr, b[:4]))
        if s.hi < s.hn: return s.head(c)
        if s.n < s.n0: return s.samp(c)
        if s.cs: s.cs -= 1; return
        if c == 13: return s.line()
        s.s += chr(c)
        if len(s.s) > 256: s.s = s.s[-64:]

    def head(s, c):
        if s.hi == 0: s.len, s.hd = (c + 1) & 255, [13]
        s.hd.append(c)
        if s.hi == 1:
            s.ch, s.ci = (c + 1) & 255, 0; s.hn = ((s.ch + 1) >> 1) + 2
            if s.ch > 32: s.ch, s.hn = 1, 0
        elif s.hi > 1:
            for x in (c >> 4, c & 15):
                if s.ci < s.ch: s.div[s.ci] = x + 1; s.n0 += s.len // (x + 1); s.ci += 1
            if s.ci == s.ch:
                s.odd = False; s.c = s.pi = 0; s.pat, s.pn, s.pc = s.hd, s.n0, s.cs
        s.hi += 1

    def samp(s, c):
        if s.bits == 8: s.cb(0, c); s.next(); s.n += 1
        elif s.odd: s.odd = False; s.cb(s.c, (s.t + c) & 65535); s.next(); s.n += 1
        else: s.t, s.odd = c << 8, True
        if s.n0 and s.n == s.n0: s.n = s.n0 = 0

    def next(s):
        while True:
            s.c += 1
            if s.c >= s.ch: s.c = 0; s.pi = (s.pi + 1) % max(s.len, 1)
            if s.pi % s.div[s.c] == 0: return

    def line(s):
        x, s.s = s.s, ""; t, _, v = x.partition("="); s.tag(x)
        if t in ("w", "x"):
            s.cs = 0
            if t == "x" and len(v) == 6:
                try: j, k = int(v[:4], 16), int(v[4:], 16)
                except ValueError: return
                if ((j >> 8) + (j & 255)) & 255 != k: return
                s.cs = 2
            s.bits, s.hn, s.hi, s.n, s.n0 = 12, 2, 0, 0, 0
        elif t == "X": s.ch, s.n, s.n0, s.bits = 3, 0, 24, 12
        elif t in ("8", "W"): s.bits, s.ch, s.n, s.n0, s.pi, s.len = (12 if t == "W" else 8), 1, 0, 32, 0, 32


class Beats:
    """反相、0.5–8 Hz 帶通，抓每拍上升最陡的一點"""
    def __init__(s, out):
        def q(f, hp):
            w = 2 * math.pi * f / FS; c = math.cos(w); a = math.sin(w) / (2 * math.sqrt(2)); z = 1 + a
            b = [(1 + c) / 2 / z, -(1 + c) / z] if hp else [(1 - c) / 2 / z, (1 - c) / z]
            return b[0], b[1], b[0], -2 * c / z, (1 - a) / z
        s.h, s.l, s.hs, s.ls = q(.5, True), q(8, False), [0.] * 4, [0.] * 4
        s.N, s.y1, s.g1, s.g2, s.win, s.wm, s.th = 0, 0., 0., 0., [], 0., None
        s.cand, s.last, s.brk, s.out, s.grav, s.mv = None, -1, True, out, None, deque(maxlen=500)

    @staticmethod
    def bq(x, c, s):
        y = c[0] * x + c[1] * s[0] + c[2] * s[1] - c[3] * s[2] - c[4] * s[3]
        s[1], s[0], s[3], s[2] = s[0], x, s[2], y
        return y

    def gap(s): s.last, s.brk, s.cand = -1, True, None

    def motion(s, a):
        g = [(v - 32768) / 8192 for v in a]
        if s.grav is None: s.grav = g; return
        m = 0
        for k in range(3): s.grav[k] += .05 * (g[k] - s.grav[k]); m += (g[k] - s.grav[k]) ** 2
        if m > .0144: s.mv.append(s.N)

    def add(s, v):
        if not s.N: s.v0 = v
        s.N += 1; y = s.bq(s.bq(s.v0 - v, s.h, s.hs), s.l, s.ls); g = y - s.y1; s.y1 = y
        if s.N > 250 and g > s.wm: s.wm = g
        if s.N % 375 == 0:
            s.win = (s.win + [s.wm])[-6:]; s.wm = 0.
            if len(s.win) > 1: s.th = .45 * sorted(s.win)[(len(s.win) - 1) // 2]
        if s.th is not None:
            if s.g1 > s.th and s.g1 >= s.g2 and s.g1 > g:
                d = s.g2 - 2 * s.g1 + g; at = s.N - 1 + (.5 * (s.g2 - g) / d if d else 0)
                if not s.cand or s.g1 > s.cand[1]: s.cand = (at, s.g1)
            if s.cand and s.N - s.cand[0] > 75: i = s.cand[0]; s.cand = None; s.peak(i)
        s.g2, s.g1 = s.g1, g

    def peak(s, i):
        if s.last < 0: s.last = i; return
        p, d = s.last, i - s.last
        if d < 100: return
        s.last = i
        s.out(d * 4., i, s.brk, any(p - 25 <= n <= i + 25 for n in s.mv)); s.brk = False


class Recorder:
    def __init__(s, folder):
        s.dir = folder; folder.mkdir(parents=True, exist_ok=True); folder.chmod(0o700)
        s.raw, s.rr, s.tg = open(folder / "raw.bin", "ab"), open(folder / "rr.csv", "a"), open(folder / "tags.csv", "a")
        if not s.rr.tell(): s.rr.write("time,rr_ms,after_gap,motion\n")
        if not s.tg.tell(): s.tg.write("time,tag\n")
        s.beats, s.ax = Beats(s.beat), [0, 0, 0]
        s.start = time.time(); s.samples = s.lost = s.links = 0; s.rssi = s.batt = None
        s.recent, s.at, s.state, s.saved, s.skip = deque(maxlen=20), 0., "尋找手錶", 0., True
        s.link()

    def link(s):
        s.fr, s.st, s.skip = Frames(), Stream(s.sample, s.tag), True; s.beats.gap()

    def beat(s, ms, i, brk, mov):
        s.rr.write(f"{s.at - (s.beats.N - i) / FS:.3f},{ms:.1f},{int(brk)},{int(mov)}\n")
        if not mov and 300 <= ms <= 2000: s.recent.append(ms)

    def sample(s, c, v):
        if s.skip: return            # 重連後先送來的是上次停止前的殘留資料
        if c < 3:
            s.ax[c] = v
            if c == 2: s.beats.motion(s.ax)
        elif c == 3: s.samples += 1; s.beats.add(v)

    def tag(s, x):
        if x == "w" or x.startswith("x=") or not (0 < len(x) <= 60) or not all(32 <= ord(c) < 127 for c in x): return
        if x.startswith("ST=1"): s.skip = False
        if x.startswith("BAT="):
            try: s.batt = float(x[4:].split()[0])
            except (ValueError, IndexError): pass
        s.tg.write(f'{s.at:.1f},"{x}"\n')

    def data(s, d):
        s.at = time.time(); s.raw.write(struct.pack("<dB", s.at, len(d)) + d)
        f = s.fr.decode(d)
        if not f: return
        if f[0]: s.lost += 1; s.beats.gap(); s.st.resync()
        for c in f[1]: s.st.feed(c)
        if s.at - s.saved > 10: s.save()

    def save(s):
        s.saved = time.time()
        for f in (s.raw, s.rr, s.tg): f.flush()
        o = dict(start=s.start, now=s.saved, last_data=s.at, samples=s.samples, lost=s.lost, links=s.links, rssi=s.rssi,
                 battery=s.batt, hr=round(60000 / st.mean(s.recent)) if len(s.recent) > 4 else None, state=s.state, pid=os.getpid())
        t = s.dir / "status.tmp"; t.write_text(json.dumps(o, ensure_ascii=False)); t.replace(s.dir / "status.json")


def is_watch(ad):
    v = ad.manufacturer_data.get(MFG)
    return bool(v and len(v) >= 6 and v[0] == 0x62 and v[1] == 0 and v[4] == DID & 255 and v[5] == DID >> 8)


async def scan(sec):
    from bleak import BleakScanner
    hit = {}; ev = asyncio.Event()
    def cb(d, ad):
        if is_watch(ad): hit["d"], hit["r"] = d, ad.rssi; ev.set()
    async with BleakScanner(cb):
        try: await asyncio.wait_for(ev.wait(), sec)
        except asyncio.TimeoutError: pass
    return hit.get("d"), hit.get("r")


def quality(r): return "很穩" if r >= -70 else "勉強，可能斷斷續續" if r >= -85 else "太弱，要移近"


async def find():
    from bleak import BleakScanner
    r = []
    def cb(d, ad):
        if is_watch(ad): r.append(ad.rssi)
    print("測 15 秒，手錶先照睡覺的樣子放好…", flush=True)
    async with BleakScanner(cb): await asyncio.sleep(15)
    if not r: print("沒找到手錶。確認手機的 Bluefy 已按停止，手錶有電，再靠近一點。"); return 1
    m = round(st.median(r)); print(f"找到手錶，訊號 {m} dBm（收到 {len(r)} 次，最弱 {min(r)}）：{quality(m)}"); return 0


async def record(hours):
    from bleak import BleakClient
    R = Recorder(OUT / datetime.now().strftime("%Y-%m-%d_%H%M%S")); stop = asyncio.Event(); loop = asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM): loop.add_signal_handler(s, stop.set)
    loop.call_later(hours * 3600, stop.set); print("存到", R.dir, flush=True)
    async def nap(x):
        try: await asyncio.wait_for(stop.wait(), x)
        except asyncio.TimeoutError: pass
    while not stop.is_set():
        try:
            R.state = "尋找手錶"; R.save(); dev, r = await scan(20)
            if not dev: await nap(5); continue
            R.rssi, R.state = r, "連線中"; down = asyncio.Event()
            async with BleakClient(dev, disconnected_callback=lambda _: down.set(), timeout=20) as cl:
                R.link(); await cl.start_notify(U("fff5"), lambda _, d: R.data(bytes(d)))
                await asyncio.sleep(.5); await cl.write_gatt_char(U("fff6"), ON, response=True)
                R.links += 1; R.state = "錄製中"; R.at = time.time(); print("已連線", r, "dBm", flush=True)
                while not stop.is_set() and not down.is_set():
                    await nap(2)
                    if time.time() - R.at > 15: print("15 秒沒資料，重新連線", flush=True); break
                if not down.is_set():
                    try: await cl.write_gatt_char(U("fff6"), OFF, response=True); await asyncio.sleep(.3)
                    except Exception as e: print("停止指令沒送到：", e, flush=True)
        except Exception as e: print("連線問題：", type(e).__name__, e, flush=True)
        if not stop.is_set(): await nap(3)
    R.state = "已停止"; R.save()
    for f in (R.raw, R.rr, R.tg): f.close()
    report(R.dir)


def latest():
    a = sorted(p for p in OUT.glob("20*") if (p / "status.json").exists()); return a[-1] if a else None


def status():
    d = latest()
    if not d: print("還沒有錄過。"); return
    s = json.loads((d / "status.json").read_text()); ago = time.time() - s["now"]
    live = s["state"] != "已停止" and ago < 60; m = (s["now"] - s["start"]) / 60
    print(f"{'● ' + s['state'] if live else '○ 沒有在錄'}｜已經 {m:.0f} 分鐘，收到 {s['samples'] / FS / 60:.0f} 分鐘資料｜心率 {s['hr'] or '–'}｜"
          f"手錶電池 {s['battery'] or '–'} V｜連線 {s['links']} 次，漏封包 {s['lost']} 次")


def load(d):
    o = []
    for x in (d / "rr.csv").read_text().splitlines()[1:]:
        p = x.split(",")
        if len(p) == 4: o.append((float(p[0]), float(p[1]), p[2] == "1", p[3] == "1"))
    return o


def hrv(rr):
    ok = []
    for i, x in enumerate(rr):
        m = sorted(y[1] for y in rr[max(0, i - 5):i + 6]); m = m[len(m) // 2]
        ok.append(not x[3] and 300 <= x[1] <= 2000 and abs(x[1] - m) <= .2 * m)
    v = [x[1] for x, k in zip(rr, ok) if k]
    d = [rr[i][1] - rr[i - 1][1] for i in range(1, len(rr)) if ok[i] and ok[i - 1] and not rr[i][2]]
    if len(v) < 20 or len(d) < 15: return None
    return dict(use=sum(v) / 1000, hr=60000 / st.mean(v), rmssd=math.sqrt(st.mean(x * x for x in d)), sdnn=st.pstdev(v))


def report(d=None):
    d = d or latest()
    if not d: print("還沒有錄過。"); return
    rr, s, W = load(d), json.loads((d / "status.json").read_text()), []
    k = s["start"]
    while k < s["now"]:
        h = hrv([x for x in rr if k <= x[0] < k + 300]); W.append((k, h, h["use"] / 300 if h else 0)); k += 300
    with open(d / "windows.csv", "w") as f:
        f.write("time,hr,rmssd,sdnn,usable_pct\n")
        for t, h, u in W: f.write(f"{datetime.fromtimestamp(t):%Y-%m-%d %H:%M}," + (f"{h['hr']:.1f},{h['rmssd']:.1f},{h['sdnn']:.1f}" if h else ",,") + f",{100 * u:.0f}\n")
    g = [(t, h) for t, h, u in W if h and u >= .8]; total = (s["now"] - s["start"]) / 60
    print(f"\n=== {datetime.fromtimestamp(s['start']):%m/%d %H:%M} 到 {datetime.fromtimestamp(s['now']):%m/%d %H:%M} ===")
    print(f"總長 {total:.0f} 分鐘，收到 {s['samples'] / FS / 60:.0f} 分鐘｜連線 {s['links']} 次，漏封包 {s['lost']} 次｜手錶電池 {s['battery'] or '–'} V")
    print(f"每 5 分鐘一段，共 {len(W)} 段，訊號合格 {len(g)} 段（可用 80% 以上）")
    if not g: print("沒有合格的段落，這次先不看 HRV。"); return
    lo = min(g, key=lambda x: x[1]["hr"]); R = [h["rmssd"] for _, h in g]
    print(f"心率 中位數 {st.median(h['hr'] for _, h in g):.0f}，最低的一段 {lo[1]['hr']:.0f}（{datetime.fromtimestamp(lo[0]):%H:%M}）\nRMSSD 中位數 {st.median(R):.0f}（{min(R):.0f}–{max(R):.0f}）")
    hours = {}
    for t, h in g: hours.setdefault(datetime.fromtimestamp(t).strftime("%m/%d %H 時"), []).append(h)
    print("時段        心率  RMSSD  合格段數")
    for k, a in hours.items(): print(f"{k}   {st.median(h['hr'] for h in a):4.0f}  {st.median(h['rmssd'] for h in a):5.0f}  {len(a):5d}")
    print(f"資料在 {d}")


def main():
    a = sys.argv[1:] or ["status"]
    if a[0] == "find": sys.exit(asyncio.run(find()))
    elif a[0] == "record": asyncio.run(record(float(a[1]) if len(a) > 1 else 10))
    elif a[0] == "status": status()
    elif a[0] == "report": report(Path(a[1]) if len(a) > 1 else None)
    else: print(__doc__)


if __name__ == "__main__": main()
