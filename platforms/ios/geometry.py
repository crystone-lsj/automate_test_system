"""Coordinates must describe the same, already oriented, visible snapshot."""
from math import isfinite

from device.contract import AdapterError, ErrorCode


def target_point(snapshot, snapshot_id, pixels, rect, *, insets=(0, 0, 0, 0),
                 covered=False, webview=None):
    """Map screenshot pixels or visual viewport CSS pixels to WDA points.
    webview is the measured screen rect of the visible viewport in WDA points.
    """
    width, height = snapshot.viewport
    pw, ph = pixels
    x, y, w, h = rect
    left, top, right, bottom = insets
    if (snapshot_id != snapshot.snapshot_id or covered or
            not all(map(isfinite, (*rect, *pixels, *insets, snapshot.scale))) or
            min(pw, ph, w, h, width, height, snapshot.scale) <= 0 or
            min(x, y, *insets) < 0 or x+w > pw or y+h > ph):
        raise AdapterError(ErrorCode.STALE, "目标过期、被遮挡或被裁切")
    ox, oy, vw, vh = webview if webview is not None else (0, 0, width, height)
    if (not all(map(isfinite, (ox, oy, vw, vh))) or min(vw, vh) <= 0 or
            min(ox, oy) < 0 or ox+vw > width or oy+vh > height or
            abs(vw/pw - vh/ph) > 0.01 * vw/pw or
            (webview is None and abs(pw - width*snapshot.scale) > 1)):
        raise AdapterError(ErrorCode.STALE, "方向、缩放或视口不符")
    px, py = ox+(x+w/2)*vw/pw, oy+(y+h/2)*vh/ph
    if not (left < px < width-right and top < py < height-bottom):
        raise AdapterError(ErrorCode.DENIED, "目标不在安全区域")
    return px, py


def service_title(screen):
    width, height = screen.size
    titles = [e for e in screen.items if e.enabled and e.role in {"text", "header"}
              and e.label in {"在线客服", "客服中心"} and e.rect[1] < height*.18
              and abs(e.rect[0]+e.rect[2]/2-width/2) < width*.15]
    inputs = [e for e in screen.items if e.enabled and e.role == "input" and e.rect[1] > height*.65]
    if len(titles) != 1 or len(inputs) != 1 or screen.alert or screen.keyboard:
        raise AdapterError(ErrorCode.TARGET, "未唯一确认独立客服页")
    return titles[0].rect


def service_back(snapshot, screen, png):
    """Recognize a single left chevron in the title's row, in either orientation."""
    if snapshot.page != "service":
        raise AdapterError(ErrorCode.PAGE)
    return chevron(snapshot, service_title(screen), png)


def course_back(snapshot, png):
    width,height = snapshot.viewport
    titles = [e for e in snapshot.elements if e.rect and e.kind in {"text","header"}
              and e.rect[1] < height*.16 and abs(e.rect[0]+e.rect[2]/2-width/2) < width*.15
              and (snapshot.page=="list" or snapshot.page=="detail" and e.label=="班级详情")]
    if len(titles)!=1 or {"diagnosis_dialog","keyboard","login_required"} & snapshot.evidence:
        raise AdapterError(ErrorCode.TARGET)
    return chevron(snapshot,titles[0].rect,png)


def chevron(snapshot, title, png):
    from io import BytesIO
    from PIL import Image

    x,y,_,h = title
    im = Image.open(BytesIO(png)).convert("L")
    k = snapshot.scale
    left, top = 0, round(y*k)
    roi = im.crop((left, top, round(min(x, 3*h)*k), round((y+h)*k)))
    ink = roi.point(lambda v: 255 if v < 135 else 0)
    box = ink.getbbox()
    if not box:
        raise AdapterError(ErrorCode.TARGET, "无返回图标")
    x0, y0, x1, y1 = box
    w, ht = x1-x0, y1-y0
    if not (0.4 < w/ht < 0.85 and (.4 if snapshot.page=="service" else .32)*h*k < ht < h*k):
        raise AdapterError(ErrorCode.TARGET, "导航栏图标不唯一")
    centers = []
    for row in range(y0, y1):
        cols = [col for col in range(x0, x1) if ink.getpixel((col, row))]
        if not cols or max(cols)-min(cols) > w*0.6:
            raise AdapterError(ErrorCode.TARGET, "非返回箭头")
        centers.append(sum(cols)/len(cols))
    mid = centers[ht//2]
    error = sum(abs(c - (mid + (w-1)*abs(2*i/(ht-1)-1)))
                for i, c in enumerate(centers)) / ht
    if min(centers[0], centers[-1])-mid < w*0.5 or error > w*0.3:
        raise AdapterError(ErrorCode.TARGET, "箭头方向或形状不符")
    return target_point(snapshot, snapshot.snapshot_id, im.size, (x0, top+y0, w, ht))
