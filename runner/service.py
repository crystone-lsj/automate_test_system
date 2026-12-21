"""Optional service DOM evidence. Always re-observe before returning."""
from device.contract import AdapterError, ErrorCode


def observe_service(queue, ticket, timeout, refresh, emit):
    # Chat initialization can change the accessibility tree during attachment.
    # Discard that observation and bind a single re-read to a new snapshot.
    for attempt in range(2):
        try:
            web = queue.observe_webview(ticket, timeout)
        except AdapterError as exc:
            if exc.code == ErrorCode.STALE and attempt == 0:
                emit(service_dom="refreshing", reason=str(exc))
                ticket, _ = refresh()
                continue
            if exc.code not in {ErrorCode.MISSING, ErrorCode.TIMEOUT, ErrorCode.STALE}:
                raise
            emit(service_dom="blocked", reason=str(exc))
        else:
            emit(service_dom="observed", root="service_root" in web.evidence,
                 title="dom_service_title" in web.evidence, back="dom_service_back" in web.evidence,
                 frame_present="frame_present" in web.evidence,
                 frame=sorted(e for e in web.evidence if e.startswith("frame:")),
                 frame_input=any(e.startswith("frame_input:") for e in web.evidence))
        return
