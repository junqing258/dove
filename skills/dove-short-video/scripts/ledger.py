"""MiniMax 任务与批次预算的预留记录：崩溃时按保守策略处理。

所有金额均为整数，单位是配置币种的百万分之一。调用本模块任何会修改账本的
函数前，调用方必须先持有任务锁。
"""

import contextlib
import fcntl
import re
import time
import uuid

from dove import atomic, read


class BudgetError(ValueError):
    pass


@contextlib.contextmanager
def batch_lock(batch_dir):
    batch_dir.mkdir(parents=True, exist_ok=True)
    with open(batch_dir / ".lock", "a+") as f:
        deadline = time.monotonic() + 10
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise BudgetError("batch lock busy")
                time.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _total(attempts):
    return sum(x.get("actual", x["reserved"]) for x in attempts.values())


def initialize(batch_dir, site, currency, batch_limit, rates):
    if site not in ("https://api.minimax.cn", "https://api.minimax.io"):
        raise BudgetError("unsupported API base")
    if (site.endswith(".cn") and currency != "CNY") or (
        site.endswith(".io") and currency != "USD"
    ):
        raise BudgetError("currency does not match site")
    if type(batch_limit) is not int or batch_limit <= 0 or not rates:
        raise BudgetError("invalid batch budget or rates")
    if any(type(v) is not int or v <= 0 for v in rates.values()):
        raise BudgetError("rates must be positive integer millionths")
    with batch_lock(batch_dir):
        path = batch_dir / "ledger.json"
        if path.exists():
            raise BudgetError("batch already exists and cannot be reinitialized")
        atomic(
            path,
            {
                "site": site,
                "currency": currency,
                "limit": batch_limit,
                "rates": rates,
                "attempts": {},
            },
        )


def reserve(
    task_dir, batch_dir, task_limit, kind, object_id, fingerprint, upper, revision, retry_of=None
):
    """发送前先预留。若两次账本写入之间崩溃，会留下一处阻塞性的不一致。"""
    if (
        type(upper) is not int
        or upper <= 0
        or type(task_limit) is not int
        or task_limit <= 0
    ):
        raise BudgetError("invalid cost ceiling or task limit")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", object_id):
        raise BudgetError("invalid object ID")
    task_path = task_dir / "budget.json"
    with batch_lock(batch_dir):
        batch_path = batch_dir / "ledger.json"
        batch = read(batch_path)
        task = (
            read(task_path)
            if task_path.exists()
            else {
                "batch": str(batch_dir.resolve()),
                "limit": task_limit,
                "attempts": {},
            }
        )
        if task["batch"] != str(batch_dir.resolve()) or task["limit"] != task_limit:
            raise BudgetError("task batch and limit are immutable")
        task_id = task_dir.name
        for aid, attempt in batch["attempts"].items():
            if attempt["task_id"] == task_id and task["attempts"].get(aid) != attempt:
                raise BudgetError(
                    "task and batch ledgers differ; reconcile before submitting"
                )
        retry_path = task_dir / "unknown-retry-authorization.json"
        authorized = read(retry_path).get("attempt_ids", []) if retry_path.exists() else []
        for aid, attempt in task["attempts"].items():
            if batch["attempts"].get(aid) != attempt:
                raise BudgetError(
                    "task and batch ledgers differ; reconcile before submitting"
                )
            if attempt["state"] == "reserved" or (attempt["state"] == "unknown" and aid not in authorized):
                raise BudgetError("unresolved paid attempt blocks new submission")
        if retry_of:
            old = task["attempts"].get(retry_of, {})
            if (retry_of not in authorized or old.get("state") != "unknown"
                or old.get("kind") != kind or old.get("object_id") != object_id
                or any(a.get("retry_of") == retry_of for a in task["attempts"].values())):
                raise BudgetError("invalid or already used retry authorization")
        counts = {}
        unauth_counts = {}
        for existing in task["attempts"].values():
            key = (existing["kind"], existing["object_id"])
            counts[key] = counts.get(key, 0) + 1
            if not existing.get("authorized_redo"):
                unauth_counts[key] = unauth_counts.get(key, 0) + 1
        redo_count = sum(max(0, n - 1) for n in unauth_counts.values())
        revoice_file = task_dir / "revoice-authorization.json"
        authorization = read(revoice_file) if revoice_file.exists() else {}
        voice_replacement = (
            kind == "tts"
            and authorization.get("revision") == revision
            and object_id in authorization.get("shot_ids", [])
            and not any(
                a["kind"] == kind
                and a["object_id"] == object_id
                and a["revision"] == revision
                for a in task["attempts"].values()
            )
        )
        video_file = task_dir / "video-redo-authorization.json"
        video_authorization = read(video_file) if video_file.exists() else {}
        authorized_video_redo = (
            kind == "video"
            and video_authorization.get("revision") == revision
            and object_id in video_authorization.get("part_ids", [])
            and not any(
                a["kind"] == kind
                and a["object_id"] == object_id
                and a["revision"] == revision
                for a in task["attempts"].values()
            )
        )
        if (
            counts.get((kind, object_id), 0)
            and redo_count >= 2
            and not voice_replacement
            and not authorized_video_redo
        ):
            raise BudgetError("task redo limit exceeded")
        if (
            _total(task["attempts"]) + upper > task_limit
            or _total(batch["attempts"]) + upper > batch["limit"]
        ):
            raise BudgetError("budget exceeded")
        aid = uuid.uuid4().hex
        attempt = {
            "id": aid,
            "task_id": task_id,
            "kind": kind,
            "object_id": object_id,
            "fingerprint": fingerprint,
            "revision": revision,
            "reserved": upper,
            "state": "reserved",
            "created_at": time.time(),
        }
        if retry_of:
            attempt["retry_of"] = retry_of
        if counts.get((kind, object_id), 0) and (
            voice_replacement or authorized_video_redo
        ):
            attempt["authorized_redo"] = True
        # 先写批次账本：中途中断最多只会多保留一笔预留。
        batch["attempts"][aid] = attempt
        atomic(batch_path, batch)
        task["attempts"][aid] = attempt
        atomic(task_path, task)
        return aid


def update(task_dir, batch_dir, aid, *, state, actual=None, remote_id=None):
    if state not in ("unknown", "submitted", "completed_unsettled", "settled"):
        raise BudgetError("invalid state")
    if actual is not None and (
        type(actual) is not int or actual < 0 or state != "settled"
    ):
        raise BudgetError("invalid settled cost")
    with batch_lock(batch_dir):
        bp, tp = batch_dir / "ledger.json", task_dir / "budget.json"
        batch, task = read(bp), read(tp)
        left, right = task["attempts"].get(aid), batch["attempts"].get(aid)
        if left is None or left != right:
            raise BudgetError(
                "task and batch ledgers differ; reconcile before updating"
            )
        allowed = {
            "reserved": {"unknown", "submitted", "completed_unsettled", "settled"},
            "unknown": {"submitted", "completed_unsettled", "settled"},
            "submitted": {"unknown", "completed_unsettled", "settled"},
            "completed_unsettled": {"settled"},
            "settled": set(),
        }
        if state not in allowed[left["state"]]:
            raise BudgetError("invalid state transition")
        if state == "submitted" and not remote_id:
            raise BudgetError("submitted video requires remote ID")
        if state == "settled" and actual is None:
            raise BudgetError("settlement requires documented cost")
        if actual is not None and actual > left["reserved"]:
            raise BudgetError("actual exceeds reserved ceiling; investigate")
        item = dict(left, state=state)
        if actual is not None:
            item["actual"] = actual
        if remote_id:
            item["remote_id"] = str(remote_id)
        # 结算时先持久化任务账本，批次账本保持保守值直到任务侧安全落盘。
        task["attempts"][aid] = item
        atomic(tp, task)
        batch["attempts"][aid] = item
        atomic(bp, batch)


def reconcile(task_dir, batch_dir, task_limit):
    """保守修复两套账本间中断的写入，绝不释放资金。"""
    with batch_lock(batch_dir):
        bp, tp = batch_dir / "ledger.json", task_dir / "budget.json"
        batch = read(bp)
        task = (
            read(tp)
            if tp.exists()
            else {
                "batch": str(batch_dir.resolve()),
                "limit": task_limit,
                "attempts": {},
            }
        )
        if task["batch"] != str(batch_dir.resolve()) or task["limit"] != task_limit:
            raise BudgetError("task batch and limit are immutable")
        ids = set(task["attempts"]) | {
            k for k, v in batch["attempts"].items() if v["task_id"] == task_dir.name
        }
        changed = []
        for aid in ids:
            left, right = task["attempts"].get(aid), batch["attempts"].get(aid)
            if left == right:
                continue
            item = dict(left or right)
            if left and right:
                for field in (
                    "id",
                    "task_id",
                    "kind",
                    "object_id",
                    "fingerprint",
                    "revision",
                    "reserved",
                    "created_at",
                    "retry_of",
                    "authorized_redo",
                ):
                    if left.get(field) != right.get(field):
                        raise BudgetError(
                            "conflicting attempt identity; manual investigation required"
                        )
                ids_remote = {
                    v["remote_id"] for v in (left, right) if v.get("remote_id")
                }
                if len(ids_remote) > 1:
                    raise BudgetError("conflicting remote IDs")
                if ids_remote:
                    item["remote_id"] = ids_remote.pop()
            item.pop("actual", None)
            item["state"] = "unknown"
            task["attempts"][aid] = item
            batch["attempts"][aid] = item
            changed.append(aid)
        if changed:
            # 即使随后再次崩溃，也只会留下旧副本或保守副本中的一份。
            atomic(bp, batch)
            atomic(tp, task)
        return changed
