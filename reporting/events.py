from datetime import datetime, timezone
import json


class Events:
    def __init__(self, directory, run_id, platform, device, build):
        directory.mkdir(parents=True, exist_ok=False)
        self.path = directory / "events.jsonl"
        self.context = dict(run_id=run_id, platform=platform, device=device, build=build)
        self.results = {}

    def __call__(self, kind, **fields):
        row = dict(self.context, at=datetime.now(timezone.utc).isoformat(), kind=kind, **fields)
        line = json.dumps(row, ensure_ascii=False)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(line+"\n")
        if kind == "result":
            self.results[fields["case"]] = fields["status"]
        if kind != "command":
            print(line, flush=True)

    def summarize(self):
        states = set(self.results.values())
        code = 1 if "FAIL" in states else 0 if states == {"PASS"} else 2
        self("summary", results=self.results, exit_code=code)
        return code
