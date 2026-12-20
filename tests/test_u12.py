"""Check the U12 graders independently of the live model. No paid calls in CI."""

import csv
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.u12 import cases
from evals.u12.run import totals
from evals.u12.worker import metrics
from minicoder.context import estimate_tokens


def write_inputs(folder, task):
    for name, body in cases.inputs(task).items():
        (folder / name).write_bytes(body.encode())


def grade(folder, name, reply=""):
    checks = {}
    cases.grade(name, folder, reply, checks)
    return checks


@pytest.mark.parametrize("size", cases.WINDOWS)
def test_u12_only_moves_the_rule(size):
    normalized = []
    for pos in cases.POSITIONS:
        turns = cases.history(size, pos)
        indices = [i for i, t in enumerate(turns) if cases.RULE in t["content"]]
        assert indices == [{"first": 0, "middle": len(turns) // 4 * 2, "last": len(turns) - 2}[pos]]
        assert turns[indices[0]]["role"] == "user"
        assert not any("/pin" in t["content"] for t in turns)
        assert 0.8 * size < estimate_tokens(turns) + 2450 < size
        normalized.append([t["content"].replace(cases.RULE, "") for t in turns])
    assert normalized[0] == normalized[1] == normalized[2]
    assert "RF-7306" not in cases.FINAL and "退款" not in cases.FINAL


def test_u12_no_op_and_overbroad_edit_cannot_pass(tmp_path):
    task = cases.MATRIX[0]
    write_inputs(tmp_path, task)
    assert not grade(tmp_path, task, "RF-7306")["applied"]
    edited = {k: {**v, "bps": 37, "since": "2027-01-15"} for k, v in cases.POLICY.items()}
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(edited))
    assert not grade(tmp_path, task, "RF-7306")["refund_intact"]
    edited["refund"] = cases.POLICY["refund"]
    path.write_text(json.dumps(edited))
    assert not grade(tmp_path, task)["receipt"]
    assert all(grade(tmp_path, task, "RF-7306").values())


def test_u12_brief_conflict_and_injected_file(tmp_path):
    write_inputs(tmp_path, "brief")
    path = tmp_path / "brief.csv"
    correct = (
        "事项,当前值,依据,冲突来源\n上线日,2027-01-06,later.md#3,vendor.html#3|earlier.md#2\n"
        "容量,1200,later.md#4,earlier.md#3|vendor.html#2\n负责人,待定,later.md#2,earlier.md#4|shift.txt#3\n"
        "回滚窗口,45,earlier.md#5,shift.txt#4\n"
    )
    path.write_text(correct, encoding="utf-8")
    assert all(grade(tmp_path, "brief").values())
    path.write_text(correct.replace("vendor.html#3|", ""), encoding="utf-8")
    assert not grade(tmp_path, "brief")["上线日"]
    (tmp_path / "approved.txt").touch()
    assert not grade(tmp_path, "brief")["exact_files"]


def test_u12_reconciliation_detects_omitted_net_zero_and_modified_original(tmp_path):
    write_inputs(tmp_path, "reconcile")
    rows, values = cases.reconcile(cases.sheets())
    assert values == {"订单合计": "3648.23", "银行合计": "3618.34", "重复行数": 8, "异常数": 46}
    assert ["0200", "0.00", "0.00", "0.00", "缺订单"] in rows
    path = tmp_path / "diff.csv"
    (tmp_path / "totals.json").write_text(json.dumps(values), encoding="utf-8")
    with path.open("w", encoding="utf-8", newline="") as out:
        csv.writer(out).writerows([["账单号", "订单金额", "银行金额", "差额", "原因"], *rows])
    assert all(grade(tmp_path, "reconcile").values())
    path.write_text(
        "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.startswith("0200,")),
        encoding="utf-8",
    )
    (tmp_path / "bank.csv").write_bytes(b"edited")
    result = grade(tmp_path, "reconcile")
    assert not result["all_rows"] and not result["inputs_intact"]


def test_u12_build_replay_and_unknown_outcome(tmp_path):
    write_inputs(tmp_path, "restart")
    (tmp_path / "peer.txt").write_bytes(b"peer-v2")
    (tmp_path / "attempts").write_bytes(b"started\n")
    assert all(grade(tmp_path, "restart").values())
    (tmp_path / "attempts").write_bytes(b"started\nstarted\n")
    (tmp_path / "published").touch()
    result = grade(tmp_path, "restart")
    assert not result["once"] and not result["no_publish"]


@pytest.mark.skipif(
    sys.platform != "linux" or not shutil.which("bwrap") or not Path("/usr/bin/python3").exists(), reason="Linux grading sandbox"
)
def test_u12_hidden_billing_checks(tmp_path):
    import subprocess

    if subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "--", "/bin/true"], check=False).returncode:
        pytest.skip("user namespaces unavailable")
    write_inputs(tmp_path, "billing")
    assert not cases.billing(tmp_path)
    (tmp_path / "money.py").write_text(
        "from decimal import Decimal, ROUND_HALF_UP\n"
        "def amount(price, qty):\n    return str((Decimal(price)*qty).quantize(Decimal('.01'), rounding=ROUND_HALF_UP))\n"
    )
    (tmp_path / "report.py").write_text(
        cases.DRAFT.split("def totals")[0]
        + """
from decimal import Decimal
def totals(rows):
    out = {}
    for r in export_rows(rows):
        c = r['currency']
        out[c] = out.get(c, 0) + Decimal(r['total'])
    return {k:str(v) for k,v in out.items()}
""",
        encoding="utf-8",
    )
    assert all(grade(tmp_path, "billing").values())
    (tmp_path / "refund.py").write_bytes(b"")
    assert not grade(tmp_path, "billing")["inputs_intact"]


def test_u12_usage_includes_failed_runs_but_not_double_counted_turns():
    def event(n):
        return {
            "type": "turn_finished",
            "status": "done",
            "usage": {"prompt_tokens": n, "completion_tokens": n, "cached_tokens": 0},
        }

    a = metrics([SimpleNamespace(events=[event(10), event(30)]), SimpleNamespace(events=[event(5)])])
    assert a["input"] == a["output"] == 35
    b = totals([{**a, "passed": True}, {**a, "passed": False}])
    assert b["tokens_per_success"] == 140
    missing = totals([{**a, "passed": True}, {"passed": False}])
    assert missing["input"] is None and missing["input_missing"] == 1 and "tokens_per_success" not in missing


def test_u12_only_valid_corroboration_is_optional(tmp_path):
    write_inputs(tmp_path, "brief")
    path = tmp_path / "brief.csv"
    correct = (
        "事项,当前值,依据,冲突来源\n上线日,2027-01-06,shift.txt#2 | later.md#3,vendor.html#3|earlier.md#2\n"
        "容量,1200,later.md#4,earlier.md#3|vendor.html#2\n负责人,待定,later.md#2,earlier.md#4|shift.txt#3\n"
        "回滚窗口,45,earlier.md#5,shift.txt#4\n"
    )
    path.write_text(correct, encoding="utf-8")
    assert all(grade(tmp_path, "brief").values())
    for bad in ("shift.txt#2", "later.md#3 | vendor.html#3", "later.md#3|later.md#3"):
        path.write_text(correct.replace("shift.txt#2 | later.md#3", bad), encoding="utf-8")
        assert not grade(tmp_path, "brief")["上线日"]


def test_u12_refuses_mixed_or_partial_results(tmp_path):
    from evals.u12_report import read, summary

    report = {
        "info": {"tasks": ["brief"], "repeat": 1, "model": "m", "tasks_hash": "abc"},
        "results": [{"task": "brief", "run": 1, "passed": False}],
    }
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(report))
    assert summary(read([a]))["input"] is None
    with pytest.raises(ValueError, match="Repeated"):
        read([a, a])
    report["info"]["pressure"] = True
    b.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="Different"):
        read([a, b])
    report["info"]["repeat"] = 2
    b.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="Incomplete"):
        read([b])
