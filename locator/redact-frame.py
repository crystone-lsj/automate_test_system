"""Mask the entire source before producing either a full frame or a crop."""
import json,sys,cv2,numpy as np
meta=json.loads(sys.stdin.buffer.readline())
frame=cv2.imdecode(np.frombuffer(sys.stdin.buffer.read(),dtype=np.uint8),cv2.IMREAD_COLOR)
h,w=frame.shape[:2]
if abs((w/h)/meta['aspect']-1)>.04: raise ValueError('orientation mismatch')
for x,y,rw,rh in meta['mask']:
    cv2.rectangle(frame,(max(0,int(x*w)-12),max(0,int(y*h)-10)),(int((x+rw)*w)+12,int((y+rh)*h)+10),(148,148,148),-1)
face=cv2.CascadeClassifier(cv2.data.haarcascades+'haarcascade_frontalface_default.xml')
for x,y,a,b in face.detectMultiScale(cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY),1.15,5,minSize=(32,32)):
    cv2.rectangle(frame,(x-a//3,y-b//2),(x+a*4//3,y+b*3//2),(148,148,148),-1)
frame[:int(h*.027)]=185
if meta['crop']:
    x,y,rw,rh=meta['crop']
    frame=frame[y*h//1000:(y+rh)*h//1000,x*w//1000:(x+rw)*w//1000]
h,w=frame.shape[:2]
scale=min(1.,1152/max(w,h))
image=cv2.resize(frame,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
sys.stdout.buffer.write(cv2.imencode('.png',image)[1].tobytes())
