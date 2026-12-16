# Input and output are temporary. Retain UI layout, redact private lines locally.
import sys,json,re,cv2,numpy as np
image=cv2.imdecode(np.frombuffer(sys.stdin.buffer.read(),dtype=np.uint8),cv2.IMREAD_COLOR)
h,w=image.shape[:2]
lines=json.loads(sys.argv[1])
if not lines: raise RuntimeError('OCR unavailable')
for line in lines:
    if re.search(r'\d{6}|\d{3}[* •-]{2,}|\d{3}\s+\d{4}|手机|收货|姓名|住址|地址|路\d|号楼|小区|单元|邮箱|@|密码|验证码|账号|学员|联系人|班主任|老师|登录|[A-Za-z0-9_-]{20,}',line['label']):
        y=int(line['y']*h); bottom=int((line['y']+line['height'])*h)
        cv2.rectangle(image,(0,max(0,y-12)),(w,bottom+12),(150,150,150),-1)
face=cv2.CascadeClassifier(cv2.data.haarcascades+'haarcascade_frontalface_default.xml')
for x,y,a,b in face.detectMultiScale(cv2.cvtColor(image,cv2.COLOR_BGR2GRAY),1.15,5,minSize=(40,40)):
    cv2.rectangle(image,(x-a//3,y-b//2),(x+a*4//3,y+b*3//2),(150,150,150),-1)
image[:int(h*.025)]=185
ratio=min(1.,1152/max(h,w))
cv2.imwrite(sys.argv[2],cv2.resize(image,None,fx=ratio,fy=ratio,interpolation=cv2.INTER_AREA))
