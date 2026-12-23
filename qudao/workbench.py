"""Account-scoped channel inputs persisted until manually removed; keys stay outside run history."""

import secrets
import threading
from dataclasses import dataclass, field, replace


@dataclass(frozen=True)
class Channel:
    owner: int
    token: str = field(repr=False)
    name: str
    kind: str
    protocol: str
    url: str
    models: tuple
    key: str = field(repr=False)
    gateway: bool = False
    mapping: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: secrets.token_hex(12))
    run_id: int | None = None

    def public(self):
        data = {name: getattr(self, name) for name in
                ("id", "name", "kind", "protocol", "url", "models", "run_id", "gateway")}
        data["mapping"] = dict(self.mapping)
        return data


class Workbench:
    def __init__(self, store=None):
        self.lock = threading.RLock()
        self.store = store
        self.channels = {}
        if store:
            for payload in store.load():
                entry = Channel(owner=payload["owner"], token=payload["token"], name=payload["name"],
                                kind=payload["kind"], protocol=payload["protocol"], url=payload["url"],
                                models=tuple(payload["models"]), key=payload["key"],
                                gateway=bool(payload.get("gateway")),
                                mapping=dict(payload.get("mapping") or {}), id=payload["id"],
                                run_id=payload.get("run_id"))
                self.channels[entry.id] = entry

    def clear(self, *, owner=None, token=None):
        with self.lock:
            self.channels = {key: entry for key, entry in self.channels.items()
                             if entry.owner != owner and entry.token != token}
            if self.store:
                self.store.clear(owner=owner, token=token)

    def visible(self, owner):
        with self.lock:
            return [entry.public() for entry in self.channels.values()
                    if entry.owner == owner]

    def get(self, owner, identity):
        with self.lock:
            entry = self.channels.get(identity)
            if entry and entry.owner == owner:
                return entry

    def save(self, entry):
        with self.lock:
            self.channels[entry.id] = entry
            if self.store:
                self.store.put(entry)

    def find(self, owner, *, run_id=None, kind=None, protocol=None, url=None):
        with self.lock:
            entries = [entry for entry in self.channels.values() if entry.owner == owner]
            if run_id is not None:
                for entry in entries:
                    if entry.run_id == run_id:
                        return entry
            if kind is not None:
                for entry in reversed(entries):
                    if (entry.kind == kind and entry.protocol == protocol and entry.url == url):
                        return entry

    def remove(self, identity):
        with self.lock:
            entry = self.channels.pop(identity, None)
            if entry and self.store:
                self.store.delete(identity)
            return entry

    def started(self, entry, run_id):
        with self.lock:
            updated = replace(entry, run_id=run_id)
            self.channels[entry.id] = updated
            if self.store:
                self.store.put(updated)


def summarize(results, total):
    passed = sum(result["passed"] for result in results)
    metrics = [result["metrics"] for result in results if result.get("metrics")]
    worst = {}
    for field, aggregate in (("ttft_avg_ms", max), ("ttft_p95_ms", max), ("tps_p10", min),
                             ("stream_success", min)):
        values = [item.get(field) for item in metrics]
        worst[field] = aggregate(values) if values and None not in values else None
    warnings = sum(bool(check.get("warning")) for item in results for check in item["checks"])
    return dict(passed=passed == total, success=min(result["success"] for result in results),
                p95_ms=max(result["p95_ms"] for result in results), models=results, warnings=warnings,
                metrics=worst if metrics else None,
                checks=[dict(name="模型验收", ok=passed == total, detail=f"达标 {passed} / {total} 个模型")])
