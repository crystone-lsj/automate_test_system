"""Run normalized local template matching in a bounded region. Never emit pixels."""
import json
import sys
import cv2
import numpy as np


def locate(image, template, roi):
    height, width = image.shape
    x, y, right, bottom = [round(n * size) for n, size in zip(roi, (width, height, width, height))]
    crop = image[y:bottom, x:right]
    if template.std() < 6 or not crop.size:
        return None
    peaks = []
    for scale in (0.5, 0.66, 0.75, 0.83, 0.9, 1, 1.1, 1.25, 1.5, 2):
        target = cv2.resize(template, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        h, w = target.shape
        if h > crop.shape[0] or w > crop.shape[1] or min(h, w) < 8:
            continue
        scores = cv2.matchTemplate(crop, target, cv2.TM_CCOEFF_NORMED)
        for _ in range(2):
            _, score, _, (u, v) = cv2.minMaxLoc(scores)
            if score < 0.82:
                break
            peaks.append((score, (x+u+w/2)/width, (y+v+h/2)/height, w/width, h/height))
            scores[max(0,v-h//2):v+h//2+1, max(0,u-w//2):u+w//2+1] = -1
    if not peaks:
        return None
    score, cx, cy, w, h = max(peaks)
    if score < 0.90 or any(s >= score-0.08 and (abs(a-cx) > w/2 or abs(b-cy) > h/2) for s,a,b,_,_ in peaks):
        return None
    return dict(confidence=score, x=cx-w/2, y=cy-h/2, width=w, height=h)


if __name__ == '__main__':
    image, template = [cv2.imread(path, cv2.IMREAD_GRAYSCALE) for path in sys.argv[1:3]]
    print(json.dumps(locate(image, template, json.loads(sys.argv[3]))))
