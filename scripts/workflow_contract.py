#!/usr/bin/env python3
"""Validate the inherited CI, Bump version and Build roles without mutations."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shlex


ROOT = Path(__file__).resolve().parents[1]
SECRETS = {
    "APPLE_DEVELOPER_ID_CERTIFICATE", "APPLE_DEVELOPER_ID_CERTIFICATE_PASSWORD",
    "KEYCHAIN_PASSWORD", "NOTARYTOOL_APPLE_ID", "NOTARYTOOL_TEAM_ID",
    "NOTARYTOOL_PASSWORD", "CODESIGN_APPLE_ID",
}
CANARY_CONDITION = ("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'"
                    " && inputs.windows_signing_canary == true && !inputs.release_call")
PROBE_CONDITION = ("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'"
                   " && inputs.windows_oidc_probe == true && !inputs.release_call")
CENTRAL_SIGNER = ("miyako/4d-windows-signing/.github/workflows/sign-windows.yml"
                  "@64b109de5473650452815bffe045dc2006abfaf4")
COMMANDS = {
    "workflow_contract.py": "python scripts/workflow_contract.py",
    "generate_icons.py": "python scripts/generate_icons.py",
    "unittest discover": "python -m unittest discover -s tests -v",
    "ci_config.py matrix": "python scripts/ci_config.py matrix",
    "test_cli.py": "python -m unittest discover -s tests -p test_cli.py -v",
    "scripts/build_cli.py": 'python scripts/build_cli.py --target "$CLI_TARGET" --language "$CLI_LANGUAGE"',
    "ci_config.py assemble": "python scripts/ci_config.py assemble",
    "ci_config.py download-tool4d": "python scripts/ci_config.py download-tool4d",
    "release_source.py --repository": 'python scripts/release_source.py --repository "$GITHUB_REPOSITORY" preflight',
    "release_source.py": 'python scripts/release_source.py --repository "$GITHUB_REPOSITORY" bump --mode "$MODE"',
    "sign_release.py": "python scripts/sign_release.py policy --root .",
    "ci_config.py validate": 'python scripts/ci_config.py validate --release --tag "$RELEASE_TAG"',
    "pip install -r tooling/requirements-workflow.txt": "python -m pip install -r tooling/requirements-workflow.txt",
    "scripts/release_assets.py": '''
signing=()
if [ "$APPLE_SIGNING" = "true" ]; then signing+=(--require-apple-signing); fi
python scripts/release_assets.py --repository "$GH_REPO" --tag "$RELEASE_TAG" \\
  --sha "$RELEASE_SHA" "${signing[@]}" --create-tag --publish
''',
}
def shell_tokens(text):
    tokens = shlex.split(text.replace("\\\n", ""), comments=True)
    if tokens and tokens[0] == "python3":
        tokens[0] = "python"
    return tokens


def invocation(step, expected, label):
    require(shell_tokens(step["run"]) == shell_tokens(expected),
            "required executable invocation: " + label)


def require(condition, message):
    if not condition:
        raise ValueError("workflow contract: " + message)


def regular(root, relative):
    path = root / relative
    require(path.is_file() and not any(p.is_symlink() for p in (path, *path.parents)),
            "required regular file: " + str(relative))
    return path


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate configuration key: " + str(key))
        result[key] = value
    return result


def configuration(root):
    value = json.loads(regular(root, "workflow-contract.json").read_text(),
                       object_pairs_hook=unique)
    require(isinstance(value, dict) and set(value) == {"schema", "profile", "version_surfaces"},
            "unsupported configuration fields")
    require(type(value["schema"]) is int and value["schema"] == 1
            and value["profile"] == "cli-universal-v1", "unsupported workflow profile")
    require(isinstance(value["version_surfaces"], list), "version_surfaces must be an array")
    identities = set()
    for surface in value["version_surfaces"]:
        require(isinstance(surface, dict), "version surface must be an object")
        kind = surface.get("kind")
        fields = ({"kind", "path", "pointer"} if kind == "json-pointer"
                  else {"kind", "path", "prefix", "suffix", "count"})
        require(kind in {"json-pointer", "literal"} and set(surface) == fields,
                "unsupported version surface")
        path = surface["path"]
        require(isinstance(path, str) and path and "\\" not in path and ":" not in path
                and not PurePosixPath(path).is_absolute()
                and all(part not in {"", ".", ".."} for part in path.split("/"))
                and path.split("/")[0] not in {".git", ".github", "build", "dist", ".tools"}
                and path not in {"workflow-contract.json", "release-policy.json"},
                "unsafe version surface path")
        if kind == "json-pointer":
            pointer = surface["pointer"]
            require(isinstance(pointer, str) and pointer.startswith("/")
                    and not re.search(r"~(?![01])", pointer), "invalid version JSON pointer")
            identity = (path, kind, pointer)
        else:
            require(all(isinstance(surface[field], str) and surface[field]
                        for field in ("prefix", "suffix"))
                    and type(surface["count"]) is int and surface["count"] > 0,
                    "literal surface requires delimiters and a positive exact count")
            identity = (path, kind, surface["prefix"], surface["suffix"])
        require(identity not in identities, "duplicate version surface")
        identities.add(identity)
    return value


def yaml_document(path):
    try:
        import yaml
    except ImportError as error:
        raise ValueError("install tooling/requirements-workflow.txt before workflow validation") from error

    class Loader(yaml.SafeLoader):
        pass

    Loader.yaml_implicit_resolvers = {
        key: [(tag, regex) for tag, regex in entries
              if tag != "tag:yaml.org,2002:bool"]
        for key, entries in Loader.yaml_implicit_resolvers.items()
    }
    Loader.add_implicit_resolver("tag:yaml.org,2002:bool",
                                 re.compile(r"^(?:true|false)$"), list("tf"))

    def mapping(loader, node):
        require(not any(key.value == "<<" for key, _ in node.value),
                "YAML merge keys are not supported")
        return unique([(loader.construct_object(key), loader.construct_object(value))
                       for key, value in node.value])

    Loader.add_constructor("tag:yaml.org,2002:map", mapping)
    try:
        value = yaml.load(path.read_text(encoding="utf-8"), Loader=Loader)
    except yaml.YAMLError as error:
        raise ValueError("invalid workflow YAML: " + str(error)) from error
    require(isinstance(value, dict), "workflow YAML must be an object")
    return value


def validate(root=ROOT):
    root = Path(root).resolve()
    configuration(root)
    folder = root / ".github/workflows"
    require(folder.is_dir() and not folder.is_symlink(), "missing workflow directory")
    require({p.name for p in folder.iterdir()} == {"ci.yml", "bump-version.yml", "build.yml", "icons.yml"},
            "exactly ci.yml, bump-version.yml, build.yml and icons.yml are required")
    documents = {name: yaml_document(regular(root, ".github/workflows/" + name + ".yml"))
                 for name in ("ci", "bump-version", "build", "icons")}
    ci, bump, build, icons = documents["ci"], documents["bump-version"], documents["build"], documents["icons"]
    require(ci.get("name") == "CI" and bump.get("name") == "Bump version"
            and build.get("name") == "Build" and icons.get("name") == "Icons",
            "workflow names must be CI/Bump version/Build/Icons")
    ci_trigger = ci.get("on")
    require(isinstance(ci_trigger, dict), "CI triggers must be an object")
    reusable = ci_trigger.get("workflow_call")
    require(isinstance(reusable, dict) and set(reusable) == {"inputs"}, "unexpected reusable CI fields")
    calls = reusable["inputs"]
    require(isinstance(calls, dict) and all(isinstance(value, dict) for value in calls.values()),
            "reusable CI inputs must be objects")
    dispatch_inputs = ci_trigger.get("workflow_dispatch", {}).get("inputs", {})
    semantic_dispatch = {name: {key: value for key, value in fields.items() if key != "description"}
                         for name, fields in dispatch_inputs.items()}
    semantic_trigger = dict(ci_trigger, workflow_dispatch={"inputs": semantic_dispatch}, workflow_call={"inputs": {
        name: {key: value for key, value in fields.items() if key != "description"}
        for name, fields in calls.items()}})
    require(semantic_trigger == {
        "push": {"branches": ["**"]}, "pull_request": None, "workflow_dispatch": {"inputs": {
            "windows_oidc_probe": {"type": "boolean", "default": False, "required": False},
            "windows_signing_canary": {"type": "boolean", "default": False, "required": False}}},
        "workflow_call": {"inputs": {
            "source_sha": {"type": "string", "default": ""},
            "release_call": {"type": "boolean", "default": False}}},
    }, "CI triggers/reusable inputs must retain the canonical contract")
    require(icons.get("on") == {"push": {"paths": ["assets/logo.png"]}},
            "Icons must trigger only on assets/logo.png changes")
    require(icons.get("concurrency") == {
        "group": "icons-${{ github.ref }}", "cancel-in-progress": False},
        "serialize icon regeneration per selected branch")
    for document in (bump, build):
        trigger = document.get("on")
        require(isinstance(trigger, dict) and set(trigger) == {"workflow_dispatch"},
                "release-facing actions must be manual only")
    bump_inputs = bump["on"]["workflow_dispatch"]["inputs"]
    require(set(bump_inputs) == {"mode"}, "Bump version accepts only mode")
    mode = bump_inputs["mode"]
    require(mode.get("type") == "choice" and mode.get("required") is True
            and mode.get("options") == ["patch", "minor", "major"] and mode.get("default") == "patch",
            "Bump version requires patch/minor/major with default patch")
    dispatch = build["on"]["workflow_dispatch"]
    require(not (dispatch or {}).get("inputs"), "Build has no inputs: signing follows the version policy")
    require(build.get("concurrency") == {"group": "publish", "cancel-in-progress": False},
            "Build must not cancel an active publication")
    require(bump.get("concurrency") == {
        "group": "bump-version-${{ github.ref }}", "cancel-in-progress": False},
        "serialize source bumps per selected branch")
    expected_jobs = {
        "ci": {"configuration": None, "native": "configuration", "assembly": ["configuration", "native"],
               "oidc-probe": None, "canary-prepare": ["configuration", "native"],
               "canary-sign": "canary-prepare", "canary-verify": ["canary-prepare", "canary-sign"]},
        "bump-version": {"bump": None},
        "build": {"preflight": None, "native": "preflight",
                  "prepare-windows": ["preflight", "native"],
                  "sign-windows": "prepare-windows",
                  "finalize-windows": ["preflight", "prepare-windows", "sign-windows"],
                  "compile": ["preflight", "native", "finalize-windows"],
                  "publish": ["preflight", "compile"]},
        "icons": {"regenerate": None},
    }
    for name, document in documents.items():
        require(document.get("permissions") == {"contents": "read"}, "default contents permission must be read")
        jobs = document["jobs"]
        # GitHub rejects entire workflow files whose job identifiers start with
        # a digit: the run is created, fails, and carries zero jobs/check runs
        # while being labeled by the file path instead of the workflow name.
        # Observed live with a job id "4d-acceptance" (miyako/webp run
        # 44876802506); the renamed identical file parsed and ran (44876936674).
        for job_name in jobs:
            require(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", job_name),
                    "job identifiers must start with a letter or underscore "
                    "(the workflow file is invalid otherwise): " + name + ":" + job_name)
        require(set(jobs) == set(expected_jobs[name]), "unsupported job graph: " + name)
        for job_name, job in jobs.items():
            require(job.get("needs") == expected_jobs[name][job_name], "missing mandatory job dependency")
            permissions = ({"contents": "write"} if (name, job_name) in {
                ("bump-version", "bump"), ("build", "publish"), ("icons", "regenerate")}
                else {"contents": "read", "actions": "read", "id-token": "write"} if (name, job_name) == ("build", "sign-windows")
                else {"contents": "read", "actions": "read"} if (name, job_name) == ("build", "finalize-windows")
                else {"contents": "read"} if (name, job_name) == ("build", "prepare-windows")
                else {"contents": "read", "actions": "read", "id-token": "write"} if (name, job_name) == ("build", "native")
                else {"contents": "read", "id-token": "write"} if (name, job_name) == ("ci", "oidc-probe")
                else {"contents": "read", "actions": "read", "id-token": "write"} if (name, job_name) == ("ci", "canary-sign")
                else {"contents": "read", "actions": "read"} if (name, job_name) == ("ci", "canary-verify")
                else {"contents": "read"} if (name, job_name) == ("ci", "canary-prepare")
                else {"contents": "read"} if (name, job_name) == ("build", "compile")
                else None)
            require(job.get("permissions") == permissions, "unexpected job write permission")
            require(name == "ci" or "if" not in job, "release jobs cannot bypass acceptance")
            require("continue-on-error" not in job, "job failure bypass prohibited")
            for step in job.get("steps", []):
                require("continue-on-error" not in step, "step failure bypass prohibited")
                if step.get("uses") == "actions/checkout@v4":
                    expected_ref = ("${{ inputs.source_sha || github.sha }}" if name == "ci" else
                                    "${{ github.sha }}" if job_name in {"bump", "preflight", "regenerate"}
                                    else "${{ needs.preflight.outputs.source_sha }}")
                    require(step.get("with", {}).get("ref") == expected_ref, "checkout must use canonical source SHA")
                    if job_name in {"bump", "preflight", "publish", "regenerate"}:
                        require(step["with"].get("fetch-depth") == 0, "release source requires full history")
    native = build["jobs"]["native"]
    require(native.get("uses") == "./.github/workflows/ci.yml"
            and native.get("with") == {"source_sha": "${{ needs.preflight.outputs.source_sha }}", "release_call": True},
            "Build must reuse CI at the dispatch SHA without duplicate host acceptance")

    probe = ci["jobs"]["oidc-probe"]
    probe_steps = probe.get("steps", [])
    require(probe.get("if") == PROBE_CONDITION and len(probe_steps) == 1
            and set(probe_steps[0]) == {"name", "shell", "run"}
            and probe_steps[0]["shell"] == "bash"
            and hashlib.sha256(probe_steps[0]["run"].encode()).hexdigest()
            == "05d9a58c83f24867e3d9e0ff0aff3353442af1afb918848f2d7df2270f05143b",
            "OIDC probe must only report the subject on explicit main dispatch")
    prepare, sign, verify = (ci["jobs"][name] for name in
                             ("canary-prepare", "canary-sign", "canary-verify"))
    require(all(job.get("if") == CANARY_CONDITION for job in (prepare, sign, verify)),
            "signing canary requires explicit main dispatch")
    require(set(sign) == {"needs", "if", "permissions", "uses", "with"}
            and sign["uses"] == CENTRAL_SIGNER and sign["with"] == {
                "unsigned-artifact-id": "${{ needs.canary-prepare.outputs.artifact-id }}",
                "unsigned-artifact-digest": "${{ needs.canary-prepare.outputs.artifact-digest }}"},
            "canary must call the pinned central signer with exact artifact outputs")
    require(prepare.get("outputs") == {
        "artifact-id": "${{ steps.unsigned.outputs.artifact-id }}",
        "artifact-digest": "${{ steps.unsigned.outputs.artifact-digest }}"},
        "canary upload outputs are required")
    def normalized(job):
        return [{k: v for k, v in step.items() if k != "name"} for step in job["steps"]]
    checkout = {"uses": "actions/checkout@v4", "with": {"ref": "${{ inputs.source_sha || github.sha }}"}}
    setup = {"uses": "actions/setup-python@v5", "with": {"python-version": "3.12"}}
    download = {"uses": "actions/download-artifact@v4",
                "with": {"name": "cli-windows-x64", "path": "build/windows-x64"}}
    snapshot = {"run": "python scripts/windows_signing_provenance.py snapshot"}
    require(normalized(prepare) == [
        checkout, setup, download, snapshot,
        {"id": "unsigned", "uses": "actions/upload-artifact@v4", "with": {
            "name": "windows-unsigned-${{ github.run_id }}-${{ github.run_attempt }}",
            "path": "build/windows-x64/docling.exe\nbuild/windows-x64/engine/docling-rs.exe\n",
            "if-no-files-found": "error", "retention-days": 7, "compression-level": 0}}],
        "canary must upload only verified native executables")
    require(normalized(verify) == [
        checkout, setup, download, snapshot,
        {"uses": "actions/download-artifact@v4", "with": {
            "artifact-ids": "${{ needs.canary-sign.outputs.signed-artifact-id }}",
            "path": "build/windows-central", "merge-multiple": True}},
        {"env": {
            "GH_TOKEN": "${{ github.token }}",
            "SIGNED_ARTIFACT_ID": "${{ needs.canary-sign.outputs.signed-artifact-id }}",
            "SIGNED_ARTIFACT_DIGEST": "${{ needs.canary-sign.outputs.signed-artifact-digest }}",
            "UNSIGNED_ARTIFACT_ID": "${{ needs.canary-prepare.outputs.artifact-id }}",
            "UNSIGNED_ARTIFACT_DIGEST": "${{ needs.canary-prepare.outputs.artifact-digest }}"},
         "run": "python scripts/windows_signing_provenance.py central"},
        {"run": "python scripts/windows_signing_provenance.py finalize"},
        {"uses": "actions/upload-artifact@v4", "with": {
            "name": "windows-signing-canary-verified", "path": "build/windows-x64",
            "if-no-files-found": "error", "retention-days": 7}}],
        "canary must verify central evidence and native provenance")

    def command(job, needle, condition=None):
        steps = job["steps"]
        matches = [(index, step) for index, step in enumerate(steps) if needle in step.get("run", "")]
        require(len(matches) == 1, "required unique entry point: " + needle)
        require(matches[0][1].get("if") == condition, "required step cannot be skipped: " + needle)
        if needle in COMMANDS:
            invocation(matches[0][1], COMMANDS[needle], needle)
        return matches[0]

    version = build["jobs"]["preflight"]
    guard = version["steps"][0]
    guard_commands = [tokens for line in guard.get("run", "").splitlines()
                      if (tokens := shell_tokens(line))]
    require(guard.get("if") == "github.ref != 'refs/heads/main'"
            and len(guard_commands) == 2 and guard_commands[0][0] == "echo"
            and guard_commands[1] == ["exit", "1"], "Build requires a fail-closed main guard")
    order = [command(version, needle)[0] for needle in (
        "scripts/workflow_contract.py", "release_source.py --repository",
        "ci_config.py validate", "sign_release.py")]
    require(order == sorted(order), "release preparation order changed")
    require(version["outputs"] == {
        "source_sha": "${{ steps.source.outputs.source_sha }}", "release_tag": "${{ steps.source.outputs.release_tag }}",
        "apple_signing": "${{ steps.signing_policy.outputs.apple_signing }}"},
        "preflight outputs must identify the dispatch SHA/source version/policy")
    source = command(version, "release_source.py --repository")[1]
    require(source.get("id") == "source" and source.get("env") == {"GH_TOKEN": "${{ github.token }}"},
            "preflight must check authenticated remote availability")
    bump_job = bump["jobs"]["bump"]
    require(command(bump_job, "scripts/workflow_contract.py")[0]
            < command(bump_job, "release_source.py")[0], "validate before source mutation")
    require(command(bump_job, "release_source.py")[1].get("env") == {"MODE": "${{ inputs.mode }}"},
            "source-only bump consumes the semantic selector")
    require(command(version, "ci_config.py validate")[1].get("env") == {
        "FOURD_ENABLED": "${{ vars.FOURD_ENABLED }}", "RELEASE_TAG": "${{ steps.source.outputs.release_tag }}"},
        "preflight requires explicit hosted 4D opt-in for the source version")
    for job, allowed in ((bump_job, {"workflow_contract.py", "release_source.py",
                                    "pip install -r tooling/requirements-workflow.txt"}),
                         (version, {"workflow_contract.py", "release_source.py --repository",
                                    "ci_config.py validate", "sign_release.py",
                                    "pip install -r tooling/requirements-workflow.txt"})):
        for step in job["steps"]:
            if step is guard:
                continue
            if "run" in step:
                require(sum(needle in step["run"] for needle in allowed) == 1,
                        "source preparation cannot build, tag, release or dispatch")
            else:
                require(step.get("uses") in {"actions/checkout@v4", "actions/setup-python@v5"},
                        "source preparation may only use checkout and Python setup")
        require(sum(step.get("uses") == "actions/checkout@v4" for step in job["steps"]) == 1,
                "source preparation requires exactly one immutable checkout")
    compile_job = build["jobs"]["compile"]
    require(compile_job["env"].get("RELEASE_SHA") == "${{ needs.preflight.outputs.source_sha }}"
            and compile_job["env"].get("RELEASE_TAG") == "${{ needs.preflight.outputs.release_tag }}",
            "compiler/signing environment must use the version SHA/tag")
    command(compile_job, "ci_config.py validate")
    command(compile_job, "ci_config.py download-tool4d")
    acceptance = [step for step in compile_job["steps"] if "scripts/accept_hosted.py" in step.get("run", "")]
    require(len(acceptance) == 2, "require separate unsigned/signed acceptance branches")
    for step, enabled in zip(acceptance, ("false", "true")):
        require(step.get("if") == "needs.preflight.outputs.apple_signing == '" + enabled + "'",
                "acceptance must follow effective signing policy")
        require(("--require-apple-signing" in step["run"]) == (enabled == "true"),
                "signing cannot be downgraded")
        expected = ('python scripts/accept_hosted.py --repository "$GITHUB_REPOSITORY" '
                    '--tool4d .tools/tool4d.app/Contents/MacOS/tool4d --tag "$RELEASE_TAG"'
                    + (" --require-apple-signing" if enabled == "true" else ""))
        invocation(step, expected, "final package acceptance")
        require(step.get("env", {}) == ({key: "${{ secrets." + key + " }}" for key in SECRETS}
                                       if enabled == "true" else {}), "signing secret contract changed")
    prepare = build["jobs"]["prepare-windows"]
    sign_job = build["jobs"]["sign-windows"]
    final = build["jobs"]["finalize-windows"]
    require(sign_job.get("uses") == CENTRAL_SIGNER and sign_job.get("with") == {
        "unsigned-artifact-id": "${{ needs.prepare-windows.outputs.artifact-id }}",
        "unsigned-artifact-digest": "${{ needs.prepare-windows.outputs.artifact-digest }}"},
        "central signing must use the pinned workflow and exact unsigned artifact outputs")
    require(set(sign_job) == {"needs", "permissions", "uses", "with"},
            "central signing may not execute caller steps or receive secrets")
    require(prepare.get("outputs") == {
        "artifact-id": "${{ steps.unsigned.outputs.artifact-id }}",
        "artifact-digest": "${{ steps.unsigned.outputs.artifact-digest }}"},
        "unsigned artifact identity must come from upload")
    def normalized(job):
        return [{k: v for k, v in step.items() if k != "name"} for step in job["steps"]]
    checkout = {"uses": "actions/checkout@v4",
                "with": {"ref": "${{ needs.preflight.outputs.source_sha }}"}}
    setup = {"uses": "actions/setup-python@v5", "with": {"python-version": "3.12"}}
    download = {"uses": "actions/download-artifact@v4",
                "with": {"name": "cli-windows-x64", "path": "build/windows-x64"}}
    snapshot = {"run": "python scripts/windows_signing_provenance.py snapshot"}
    require(normalized(prepare) == [
        checkout, setup,
        {"run": "python -m unittest discover -s tests -p test_windows_signing_provenance.py -v"},
        download, snapshot,
        {"id": "unsigned", "uses": "actions/upload-artifact@v4", "with": {
            "name": "windows-unsigned-${{ github.run_id }}-${{ github.run_attempt }}",
            "path": "build/windows-x64/docling.exe\nbuild/windows-x64/engine/docling-rs.exe\n",
            "if-no-files-found": "error", "retention-days": 7, "compression-level": 0}}],
        "Windows preparation must verify and upload only the exact native binaries")
    require(normalized(final) == [
        checkout, setup, download, snapshot,
        {"uses": "actions/download-artifact@v4", "with": {
            "artifact-ids": "${{ needs.sign-windows.outputs.signed-artifact-id }}",
            "path": "build/windows-central", "merge-multiple": True}},
        {"env": {
            "GH_TOKEN": "${{ github.token }}",
            "SIGNED_ARTIFACT_ID": "${{ needs.sign-windows.outputs.signed-artifact-id }}",
            "SIGNED_ARTIFACT_DIGEST": "${{ needs.sign-windows.outputs.signed-artifact-digest }}",
            "UNSIGNED_ARTIFACT_ID": "${{ needs.prepare-windows.outputs.artifact-id }}",
            "UNSIGNED_ARTIFACT_DIGEST": "${{ needs.prepare-windows.outputs.artifact-digest }}"},
         "run": "python scripts/windows_signing_provenance.py central"},
        {"run": "python scripts/windows_signing_provenance.py finalize"},
        {"uses": "actions/upload-artifact@v4", "with": {
            "name": "cli-windows-x64-signed", "path": "build/windows-x64",
            "if-no-files-found": "error", "retention-days": 7}}],
        "Windows finalization must verify central evidence and native provenance before upload")
    downloads = {step["with"].get("name") for step in compile_job["steps"]
                 if step.get("uses") == "actions/download-artifact@v4"}
    require(downloads == {"cli-macos-x64", "cli-macos-arm64", "cli-windows-x64-signed"},
            "compile must package the signed Windows CLI artifact")
    for name, document in documents.items():
        references = re.findall(r"secrets\.([A-Z_]+)", json.dumps(document))
        require(sorted(references) == (sorted(SECRETS) if name == "build" else []),
                "secret references outside the gated signing stages")
        gated_steps = {id(acceptance[1])}
        for job in document["jobs"].values():
            for step in job.get("steps", []):
                text = json.dumps(step)
                require("set-release-secrets.sh" not in text and "gh secret set" not in text,
                        "credential setup is user-owned")
                if id(step) not in gated_steps:
                    require("secrets." not in text, "secrets must only reach the gated signing stages")
    publication = command(build["jobs"]["publish"], "scripts/release_assets.py")[1]
    require("--create-tag --publish" in publication["run"]
            and '"$RELEASE_SHA"' in publication["run"], "verify accepted assets before atomic tag/publication")
    require(publication["env"].get("RELEASE_SHA") == "${{ needs.preflight.outputs.source_sha }}"
            and publication["env"].get("RELEASE_TAG") == "${{ needs.preflight.outputs.release_tag }}"
            and publication["env"].get("APPLE_SIGNING") == "${{ needs.preflight.outputs.apple_signing }}",
            "publication environment must use the accepted SHA/tag/policy")
    for needle in ("workflow_contract.py", "unittest discover", "ci_config.py matrix"):
        command(ci["jobs"]["configuration"], needle)
    icons_job = icons["jobs"]["regenerate"]
    command(icons_job, "generate_icons.py")
    command(icons_job, "git push")
    for step in icons_job["steps"]:
        run = step.get("run", "")
        require(not re.search(r"build_cli|accept_hosted|release_assets|sign_release|"
                              r"\bgh\s+release\b|\bgh\s+workflow\b|\bgit\s+tag\b", run),
                "Icons may only regenerate and commit the icon copies")
    native_job = ci["jobs"]["native"]
    require(native_job.get("runs-on") == "${{ matrix.runner }}"
            and native_job.get("strategy") == {
                "fail-fast": False, "matrix": "${{ fromJSON(needs.configuration.outputs.matrix) }}"},
            "native jobs must consume the configured target matrix")
    command(native_job, "test_cli.py")
    command(native_job, "scripts/build_cli.py")
    command(ci["jobs"]["assembly"], "ci_config.py assemble")
    for job in (native_job, ci["jobs"]["assembly"]):
        require(job.get("if") == "needs.configuration.outputs.initialized == 'true'",
                "native/assembly jobs must require initialization")
    for name, jobs in documents.items():
        for job_name, job in jobs["jobs"].items():
            if not (name == "ci" and job_name == "native") and "uses" not in job:
                expected_runner = {"assembly": "macos-15", "compile": "macos-15",
                                   "prepare-windows": "windows-latest",
                                   "finalize-windows": "windows-latest",
                                   "canary-prepare": "windows-latest",
                                   "canary-verify": "windows-latest"}.get(job_name, "ubuntu-24.04")
                require(job.get("runs-on") == expected_runner, "unsupported runner for the canonical profile")
            for step in job.get("steps", []):
                if step.get("uses") == "actions/download-artifact@v4":
                    require("if" not in step, "mandatory artifact download cannot be skipped")
                run = step.get("run", "")
                require(not re.search(r"\bgh\s+release\s+(?:create|edit|upload)\b|\bgit\s+tag\b", run),
                        "release mutations belong only in the validated publication helper")
    optional = "vars.FOURD_ENABLED == 'true' && github.ref_type != 'tag' && !inputs.release_call"
    host = command(ci["jobs"]["assembly"], "scripts/accept_hosted.py", optional)[1]
    require(host.get("if") == optional, "CI host acceptance must remain opt-in and nonduplicated")
    invocation(host, 'python scripts/accept_hosted.py --repository "$GITHUB_REPOSITORY" '
                     '--tool4d .tools/tool4d.app/Contents/MacOS/tool4d', "CI package acceptance")
    for name, job, artifacts in (
        ("ci", ci["jobs"]["assembly"], {"component-resources", "compiled-component", "component-acceptance-diagnostics"}),
        ("build", compile_job, {"compiled-release", "release-acceptance-diagnostics"}),
    ):
        uploads = {step["with"]["name"]: step for step in job["steps"]
                   if step.get("uses") == "actions/upload-artifact@v4"}
        require(set(uploads) == artifacts, "missing canonical acceptance artifacts")
        for artifact, step in uploads.items():
            if artifact.endswith("diagnostics"):
                require(step.get("if", "").startswith("always()"), "diagnostics must survive failure")
            elif artifact != "component-resources":
                require("dist/*.zip" in step["with"]["path"]
                        and "dist/*.acceptance.json" in step["with"]["path"]
                        and step["with"].get("if-no-files-found") == "error",
                        "accepted ZIP and adjacent evidence are required")
    policy = command(version, "sign_release.py")[1]
    require(policy.get("env") is None and policy.get("shell") is None,
            "signing policy comes only from release-policy.json")
    for job in (ci["jobs"]["configuration"], version, bump_job, icons_job):
        install = command(job, "pip install -r tooling/requirements-workflow.txt")[0]
        require(install < command(job, "workflow_contract.py")[0],
                "install pinned parser before contract validation")
    for helper in ("workflow_contract.py", "bump_release.py", "release_source.py", "ci_config.py", "build_cli.py",
                   "accept_hosted.py", "sign_release.py", "release_assets.py", "release_ref.py",
                   "generate_icons.py", "set-release-secrets.sh", "windows_signing_provenance.py"):
        regular(root, "scripts/" + helper)
    if (root / "release-policy.json").exists():
        regular(root, "release-policy.json")
    regular(root, "tooling/requirements-workflow.txt")
    return {"schema": 1, "profile": "cli-universal-v1", "status": "passed"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        print(json.dumps(validate(args.root)))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(2, f"workflow validation failed: {error}\n")


if __name__ == "__main__":
    main()
