"""Per-action evidence. Keep identities local; export a filtered projection."""
from .privacy import clean, protected
from .traces import digest

FACTS = ("dom:", "mode:", "cards:", "grade:", "marked:", "assignment:", "work:",
         "work_identity:", "homework_course:", "learning_card:", "pending:", "active:",
         "question:", "photos:", "term:", "quote:", "total:", "heading:", "unsubmitted:",
         "card:", "enrollment:", "block:", "choice:", "active_method:", "assignment_title:")


def facts(s):
    if protected(s):
        return []
    return sorted(clean(f) for f in s.evidence if ":" not in f or f.startswith(FACTS))


def capture(a):
    b = a.business
    identity = {k: getattr(b,k) for k in ("course","lesson","exercise","question","source_ids",
                "bound","chosen","quote","method","receipt","new") if getattr(b,k,None) is not None}
    if a.original:
        identity["original"] = a.original
    if a.write_object:
        identity["order"] = a.write_object
    if a.snap:
        # Preserve the selected row even when the destination no longer lists it.
        identity["source"] = sorted(v for v in a.snap.evidence if
            v.startswith(("class:", "assignment:", "enrollment:", "total:", "active_method:",
                          "quote:", "block:", "choice:", "homework_course:", "grade:", "mode:"))
            or (a.index is not None and any(v.startswith(f"{key}:[{a.index},")
                for key in ("card","learning_card","work","work_identity","question","unpaid"))))
    return dict(identity=identity, node=a.node, intent=a.intent, destination=a.destination,
                page=a.snap.page if a.snap else None, index=a.index, sent=False)


def projection(state, private):
    if not state:
        return {}
    out = {k:v for k,v in state.items() if k != "identity"}
    if not private:
        def safe(key, value):
            if isinstance(value,(list,tuple)):
                return [safe(key,v) for v in value]
            if key in {"order","new","source_ids","bound"} and value:
                return "id:" + digest(value)[:12]
            if isinstance(value,str):
                return clean(value)
            return value
        out["identity"] = {k:safe(k,v) for k,v in state["identity"].items()}
    return out
