"""假的藍牙：已知答案的心跳，送到一半斷線一次，重連後先送殘留資料"""
import asyncio, math, random
random.seed(3)
rr=[];t=1.0;beats=[t]
while t<420:
    r=.85+.04*math.sin(2*math.pi*.25*t)+random.gauss(0,.015); t+=r; rr.append(r*1000); beats.append(t)
d=[b-a for a,b in zip(rr,rr[1:])]; TRUE=((sum(x*x for x in d)/len(d))**.5,60000/(sum(rr)/len(rr)))
def ppg(s,j=[0]):
    while j[0]<len(beats)-1 and beats[j[0]]<s-1.2: j[0]+=1
    v=sum(math.exp(-((s-b)/.09)**2)+.35*math.exp(-((s-b-.3)/.1)**2) for b in beats[j[0]:j[0]+4])
    return int(32768-3000*v+500*math.sin(.8*s)+random.gauss(0,40))
S=bytearray(b"ST=1\rSR=250\rBAT=3.994 001 000334E6\r")
for blk in range(400*25):
    S+=b"w\r"+bytes([9,3,0x44,0x40])
    for p in range(10):
        if p%5==0:
            for a in (32768,32768,40960): S+=a.to_bytes(2,'big')
        S+=ppg((blk*10+p)/250).to_bytes(2,'big')
def pk(b):
    return [bytes([0x62,0,(i//14)&255,0x40|len(b[i:i+14]),0xF7,3])+bytes(b[i:i+14]) for i in range(0,len(b),14)]
A=pk(S); cut=len(A)//2
junk=b"w\r"+bytes([9,3,0x44,0x40])+b"\x80\x00"*16
SESS=[A[:3000]+A[3001:cut], pk(junk*20+b"ST=1\r"+bytes(S[cut*14//1:][S[cut*14:].index(b"w\r"):]))]
sent=[];n=[0]
class Ad: manufacturer_data={0x9D78:bytes([0x62,0,0,0,0xF7,3])};rssi=-61
class Other: manufacturer_data={0x9D78:bytes([0x62,0,0,0,0x11,3])};rssi=-30
class BleakScanner:
    def __init__(s,cb): s.cb=cb
    async def __aenter__(s): s.cb("other",Other);s.cb("watch",Ad);return s
    async def __aexit__(s,*a): pass
class BleakClient:
    def __init__(s,dev,disconnected_callback=None,timeout=0): assert dev=="watch"; s.dc=disconnected_callback
    async def __aenter__(s): return s
    async def __aexit__(s,*a): pass
    async def start_notify(s,u,cb): assert u.startswith("0000fff5"); s.cb=cb
    async def write_gatt_char(s,u,d,response=None):
        assert u.startswith("0000fff6"); sent.append(d.hex()); print("送",d.hex())
        if d.hex().endswith("8000") and n[0]<2: asyncio.create_task(s.go(SESS[n[0]])); n[0]+=1
    async def go(s,P):
        for i,p in enumerate(P):
            s.cb(None,bytearray(p))
            if i%500==0: await asyncio.sleep(0)
        if n[0]==1: s.dc(s)
