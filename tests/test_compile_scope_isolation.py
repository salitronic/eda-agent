# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 OpenAI
"""Compile actual patched Pascal routines against an offline host double.

The synthetic .SchDoc/.PcbDoc files are text sentinels, NOT Altium designs.
Disk SHA256 and nanosecond timestamps are real; editor/compile semantics are
simulated. This suite cannot establish Altium-native persistence or endpoints.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest
from tests.pascal_source import load

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts/altium"

ROUTINES = {
    "Main.pas": ["CanonicalFullPath", "NoteDocEdited", "DocWasEdited",
                 "ForgetDocEdited", "EdKey", "ProjectHasDirtyDocs", "ProjectNeedsCompile", "SmartCompile",
                 "InvalidateCompileCache", "InvalidateProjectCompileCache", "SaveHeldBack",
                 "ProjectMemberNames", "CountPathEntriesForMembers", "ProjectFileNeedsSave",
                 "IsLibraryDocPath", "SaveOneDocByDocRef", "SaveProjectMembers", "SaveAllDirty"],
    "Application.pas": ["App_SaveDocument", "App_StopServer"],
    "Project.pas": ["FindProjectByPath", "ProjectListsDocument", "CompileScopeReport",
                    "CompileScopeItem", "CompileDiskMembersMatch", "RecompileScopedProject",
                    "ForceRecompileIfRequested", "Proj_ForceRecompile", "Proj_GetCompileFreshness"],
}

def routine(unit, name, folder=SCRIPTS):
    source = (folder / unit).read_text(encoding="utf-8-sig")
    start = re.search(rf"(?m)^(?:Function|Procedure) {name}\b", source).start()
    end = start + re.search(r"(?m)^End;", source[start:]).end()
    return source[start:end]

def compile_host(out, baseline=False):
    fpc = os.environ.get("EDA_SCOPE_FPC") or shutil.which("fpc")
    if not fpc:
        pytest.skip("FPC unavailable; no executable Pascal result claimed")
    text = (ROOT / "tests/compile_scope_host.pas").read_text(encoding="utf-8")
    legacy = Path(os.environ.get('EDA_SCOPE_BASELINE', ''))
    overrides = {'NoteDocEdited','DocWasEdited','ForgetDocEdited','ProjectMemberNames',
                 'SaveOneDocByDocRef','SaveProjectMembers','SaveAllDirty',
                 'ForceRecompileIfRequested','Proj_ForceRecompile'}
    bodies = []
    for unit, names in ROUTINES.items():
        for name in names:
            body = routine(unit, name, legacy if baseline and name in overrides else SCRIPTS)
            if baseline and name == 'ForceRecompileIfRequested':
                body = body.replace('ForceRecompileIfRequested(', 'LegacyForceRecompileIfRequested(', 1)
                body += '''\nFunction ForceRecompileIfRequested(Project: IProject; Params, RequestId: String): String;
Begin LegacyForceRecompileIfRequested(Project, Params); Result := ''; End;'''
            bodies.append(body)
    text = text.replace("{ INSERT_ACTUAL_ROUTINES }", "\n\n".join(bodies))
    source = out / "scope_host.pas"
    source.write_text(text, encoding="utf-8")
    units = Path(fpc).resolve().parents[2] / "units/i386-win32"
    args = [fpc, "-Mdelphi", "-Fu" + str(units / "rtl"),
            "-Fu" + str(units / "rtl-objpas"), "-Fu" + str(units / "fcl-base"),
            "-Fu" + str(units / "fcl-json"), str(source)]
    build = subprocess.run(args, capture_output=True, text=True, cwd=out)
    (out / "build.log").write_text(build.stdout + build.stderr, encoding="utf-8")
    assert build.returncode == 0, build.stdout + build.stderr
    return source.with_suffix(".exe")

@pytest.fixture(scope="module")
def host(tmp_path_factory):
    return compile_host(tmp_path_factory.mktemp("scope_pascal"))

@pytest.fixture(scope="module")
def baseline_host(tmp_path_factory):
    if not os.environ.get('EDA_SCOPE_BASELINE'):
        pytest.skip('Historical source not supplied; baseline reproduction is optional')
    return compile_host(tmp_path_factory.mktemp("baseline_pascal"), baseline=True)

def stamp(path):
    return {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "mtime_ns": path.stat().st_mtime_ns}

SCENARIOS = ["direct", "implicit", "journal_only", "clean", "clean_save_off", "save_off",
             "refusal", "exception", "post_save_unreadable", "partial", "metadata", "compile_exception",
             "unsaved_member", "shared_member", "missing", "ambiguous", "basename",
             "no_project", "project_dirty", "target_alias", "read_only", "stop", "cache_b",
             "disk_membership_missing", "global_save", "cache_a_b", "completely_clean", "virtual_member",
             "needs_compile"]

@pytest.mark.parametrize("scenario", SCENARIOS)
def test_actual_pascal_scope(host, tmp_path, scenario):
    reply, state, lines, files, before, after = exercise(host, tmp_path, scenario)
    no_project = {"missing", "ambiguous", "basename", "no_project"}
    blocked = {"save_off", "unsaved_member", "shared_member", "project_dirty",
               "cache_b", "disk_membership_missing"}
    save_failed = {"refusal", "exception", "post_save_unreadable", "partial"}
    expected_error = ("NO_PROJECT" if scenario in no_project else
                      "COMPILE_SCOPE_BLOCKED" if scenario in blocked else
                      "COMPILE_SAVE_FAILED" if scenario in save_failed else
                      "COMPILE_FAILED" if scenario == "compile_exception" else None)
    assert reply["success"] == (expected_error is None)
    if expected_error:
        assert reply["error"]["code"] == expected_error
        if scenario not in no_project:
            report = reply["error"]["details"]
            assert report == lines[2] and report["failed"]
            assert report["failed"][0]["reason"]
            if scenario in blocked:
                assert report["attempted"] == report["saved"] == []
    if scenario == "post_save_unreadable":
        assert len(lines[2]["attempted"]) == 1 and lines[2]["saved"] == []
    if scenario == "stop":
        assert reply["data"]["documents_saved"] is False
        assert reply["data"]["save_policy"] == "explicit_only"
    for p in files[1:]:
        if scenario != "global_save" or p.suffix.lower()=='.prjpcb':
            assert before[str(p)] == after[str(p)], (scenario, p)
        else:
            assert before[str(p)] != after[str(p)], (scenario, p)
    if scenario != "global_save":
        assert state["b_dirty"] and state["free_dirty"]
        assert state["pcb_dirty"] == (scenario not in ("completely_clean", "needs_compile"))
        assert state["b_record"], "Saving A/Twin must not clear B/Twin's edit record"
    else:
        assert not state['b_dirty'] and not state['free_dirty'] and not state['pcb_dirty']
        assert state['saves'] == 6
    assert state["canonical_drive"] == r"C:\PROJ\B\TWIN.SCHDOC"
    assert state["canonical_unc"] == r"\\SERVER\SHARE\TWIN.SCHDOC"
    saved = scenario in {"direct", "implicit", "journal_only", "partial", "metadata",
                         "compile_exception", "post_save_unreadable", "target_alias", "global_save", "cache_a_b", "virtual_member"}
    assert (before[str(files[0])] != after[str(files[0])]) == saved
    expected_compiles = scenario in {"direct", "implicit", "journal_only", "clean",
                                    "clean_save_off", "metadata", "compile_exception", "target_alias", "read_only",
                                    "cache_a_b", "completely_clean", "virtual_member"}
    assert state["a_compiles"] == (2 if scenario == 'needs_compile' else int(expected_compiles))
    if scenario in {"direct", "implicit", "journal_only", "metadata", "target_alias"}:
        assert state["compiled_net"] == "NEW_NET U1.1 R1.1"
        assert state["saves"] == 1
    if scenario == "metadata":
        assert state["a_dirty"] and "COMPILE_METADATA" not in files[0].read_text()
    if scenario == "partial":
        assert len(lines[2]["saved"]) == 1 and len(lines[2]["failed"]) == 1
    if scenario == "cache_b":
        assert state["freshness"]["data"]["violation_count"] == -1
        assert state["cache_path"].endswith(r"B\TWIN.PRJPCB")
        assert not state["freshness"]["data"]["compile_cached"]
    if scenario == "cache_a_b":
        assert state['cache_path'].endswith(r'A\TWIN.PRJPCB')
        assert not state['freshness']['data']['compile_cached']
    if scenario == "completely_clean":
        assert state['saves'] == 0 and state['freshness']['data']['cache_reusable']
    if scenario == 'needs_compile':
        assert state['freshness']['data']['needs_compile']
        assert not state['freshness']['data']['cache_reusable']

def exercise(host, tmp_path, scenario):
    for sub in ("A", "B", "Free"):
        (tmp_path / sub).mkdir()
    files = [tmp_path / f for f in ("A/Twin.SchDoc", "A/Clean.SchDoc", "A/Second.SchDoc",
                                  "A/Board.PcbDoc", "B/Twin.SchDoc", "Free/Twin.SchDoc")]
    for p in files:
        p.write_text("OLD_NET U1.1 R1.2\n", encoding="ascii")
    for sub, members in (("A", [p.name for p in files[:4]]), ("B", ["Twin.SchDoc"])):
        project = tmp_path / sub / "Twin.PrjPcb"
        project.write_text("[Design]\nVersion=1.0\n" + "".join(
            f"[Document{i}]\nDocumentPath={name}\n" for i, name in enumerate(members, 1)), encoding="ascii")
        files.append(project)
    if scenario == "disk_membership_missing":
        files[-2].write_text("[Design]\nVersion=1.0\n", encoding="ascii")
    for p in files:
        os.utime(p, (1600000000, 1600000000))
    before = {str(p): stamp(p) for p in files}
    run = subprocess.run([str(host), str(tmp_path), scenario], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    lines = [json.loads(x) for x in run.stdout.splitlines() if x.strip()]
    reply, state = lines[:2]
    after = {str(p): stamp(p) for p in files}
    receipt = {"mode": "EXTRACTED_PASCAL_OFFLINE_HOST", "scenario": scenario,
               "before": before, "after": after, "response": reply, "state": state,
               "compile_save": lines[2] if len(lines) > 2 else None}
    (tmp_path / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return reply, state, lines, files, before, after

@pytest.mark.parametrize('scenario', ['direct', 'implicit'])
def test_deployed_pascal_reproduces_the_scope_violation(baseline_host, tmp_path, scenario):
    _, state, _, files, before, after = exercise(baseline_host, tmp_path, scenario)
    assert state['saves'] == 6
    assert all(before[str(p)] != after[str(p)] for p in files[:6])
    assert not state['b_dirty'] and not state['free_dirty'] and not state['pcb_dirty']
    # The direct legacy tool ignores project_path and compiles focused B.
    assert state['a_compiles'] == int(scenario == 'implicit')
    assert state['b_compiles'] == int(scenario == 'direct')

def test_all_implicit_entrypoints_propagate_failure_and_do_not_recompile_twice():
    fns = load(SCRIPTS / "Project.pas")
    users = {name: body for name, body in fns.items()
             if "Result := ForceRecompileIfRequested(Project, Params, RequestId);" in body}
    assert set(users) == {"Proj_GetNets", "Proj_GetComponentInfo", "Proj_GetComponentInfoBatch",
                          "Proj_GetConnectivity", "Proj_GetConnectivityBatch"}
    for name, body in users.items():
        call = body.index("Result := ForceRecompileIfRequested")
        assert "If Result <> '' Then Exit;" in body[call:call+150], name
        assert "CompileSaveReport = ''" in body[call:call+350], name

def test_workspace_flush_has_only_explicit_save_all_caller():
    users = []
    for path in SCRIPTS.glob("*.pas"):
        if path.name == "Altium_MCP.pas": continue
        for name, body in load(path, minimum=0).items():
            if name != "SaveAllDirty" and "SaveAllDirty(" in body:
                users.append(name)
    assert users == ["App_SaveAll"]
    main = load(SCRIPTS / "Main.pas")
    assert "Workspace.DM_Projects" in main["SaveAllDirty"]
    assert "Workspace.DM_FreeDocumentsProject" in main["SaveAllDirty"]

def test_exact_project_and_document_bookkeeping():
    main = load(SCRIPTS / "Main.pas")
    for name in ("NoteDocEdited", "DocWasEdited", "ForgetDocEdited", "ProjectMemberNames"):
        assert "ExtractFileName" not in main[name]
        assert "CanonicalFullPath(" in main[name]
    status = load(SCRIPTS / "StatusForm.pas")
    assert "CompileSaveReport := '';" in status["ResetItemState"]
    assert "CompileSaveNote(Result)" in status["ProcessOne"]
