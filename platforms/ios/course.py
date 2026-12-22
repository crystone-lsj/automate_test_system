"""Read the visible 学什么 course list and detail from accessibility, including duplicate titles."""
from dataclasses import replace
from io import BytesIO
import json
import re


def highlighted_mode(snap, png):
    """Only recognize the dark bold / grey tab pair. Other themes need independent evidence."""
    from PIL import Image
    tabs = [e for e in snap.elements if e.role in {"mode:在线网课","mode:线下面授"} and e.rect]
    if len(tabs)!=2 or len({e.role for e in tabs})!=2 or abs(tabs[0].rect[1]-tabs[1].rect[1])>2:
        return None
    try:
        image = Image.open(BytesIO(png)).convert("L")
    except (TypeError, OSError, ValueError):
        return None
    try:
        selected = []
        for tab in tabs:
            x,y,w,h = tab.rect
            box = tuple(round(v*snap.scale) for v in (x,y,x+w,y+h))
            if min(box)<0 or box[2]>image.width or box[3]>image.height or min(w,h)<10:
                return None
            hist = image.crop(box).histogram()
            n = sum(hist)
            if sum(hist[205:]) < n*.5:
                return None
            if sum(hist[:45]) > n*.08:
                selected.append(tab.role)
            elif sum(hist[:45]) > n*.01 or sum(hist[65:130]) < n*.04:
                return None
    finally:
        image.close()
    return selected[0] if len(selected)==1 else None


def project(snap):
    if snap.page not in {"list", "detail"}:
        return snap
    w,h = snap.viewport
    items = [e for e in snap.elements if e.rect and e.label and 0 <= e.rect[1]+e.rect[3]/2 < h]
    facts, roles = set(), {}

    def mark(role, choices, region=""):
        if len(choices) == 1 and choices[0].actionable:
            roles[choices[0]] = (role, region)

    def buttons(pattern):
        return [e for e in items if e.kind == "button" and re.fullmatch(pattern, e.label)]

    if snap.page == "list":
        headings = [e for e in items if e.kind in {"text","header"} and e.rect[1] < h*.16
                    and abs(e.rect[0]+e.rect[2]/2-w/2) < w*.15]
        if len(headings) == 1:
            facts.add("heading:"+headings[0].label)
        facts.update(e.role for e in items if e.selected and e.role.startswith("mode:"))
        headers = sorted((e for e in items if e.kind == "header" and e.rect[1] > h*.16
                          and e.actionable), key=lambda e:e.rect[1])
        if headers:
            facts.add("cards:"+str(len(headers)))
            facts.add("first_y:"+str(round(headers[0].rect[1])))
            rows = []
            for i, header in enumerate(headers):
                bottom = headers[i+1].rect[1] if i+1<len(headers) else h
                block = [e.label for e in items if header.rect[1] <= e.rect[1] < bottom]
                codes = [v for v in block if re.fullmatch(r"[A-Z]{2}\d{2}[A-Z]\d{5,}",v)]
                rows.append((not any("诊断" in v for v in block),i,header,
                             codes[0] if len(codes)==1 else None))
            for rank, (_,pos,e,code) in enumerate(sorted(rows)):
                facts.add("card:"+json.dumps([rank,e.label,code,pos],ensure_ascii=False,separators=(",",":")))
                mark("web:candidate_"+str(rank),[e])
        if any(re.fullmatch("暂无(符合条件的)?课程|暂无班级",e.label) for e in items):
            facts.add("list_empty")
    else:
        names = [e.label for e in items if e.kind=="header" and
                 re.match(r"^[【\[](线下|面授|在线|线上)[】\]]",e.label)]
        codes = [e.label for e in items if e.kind=="text" and
                 re.fullmatch(r"[A-Z]{2}\d{2}[A-Z]\d{5,}",e.label)]
        if len(names)==len(codes)==1:
            facts.update({"class:"+json.dumps([names[0],codes[0]],ensure_ascii=False,separators=(",",":")),
                          "native_class"})
        messages = [e for e in items if e.kind in {"header","text"} and "诊断" in e.label
                    and h*.2 < e.rect[1] < h*.75]
        if len(messages)==1:
            facts.add("diagnosis_dialog")
            for role,pattern in [("abandon","放弃诊断|取消"),("dialog_service","进入客服|在线客服"),
                                 ("dialog_consult","(?:联系|咨询|联系在线|咨询在线|进入在线)客服")]:
                mark("web:"+role,[e for e in buttons(pattern)
                     if messages[0].rect[1]<e.rect[1]<h*.85],"dialog")
        elif not messages and not buttons("放弃诊断|在线客服|进入客服|取消|关闭|暂不查看|稍后再说"):
            footer = [e for e in buttons("诊断后(?:添加(?:选课单)?|报名)") if e.rect[1] > h*.8]
            if len(footer)==1 and footer[0].actionable:
                mark("web:diagnose",footer,"footer")
                facts.add("diagnose_visible")
                if len(names) == 1 and any(e.label == names[0] and e.actionable for e in items):
                    facts.add("dialog_absent")
            mark("web:map",buttons("导航"))
            mark("web:footer_service",[e for e in buttons("客服") if e.rect[1]>h*.8],"footer")
    return replace(snap,evidence=snap.evidence | facts,
                   elements=tuple(replace(e,role=roles[e][0],region=roles[e][1]) if e in roles else e
                                  for e in snap.elements))
