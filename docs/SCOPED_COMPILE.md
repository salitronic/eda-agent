# Compile save scope

`proj_force_recompile(project_path="")` and `proj_get_compile_freshness(project_path="")`
accept an optional absolute loaded project path. Omitting it retains the focused-project
default. A supplied path never falls back to focus, a basename or a directory prefix.
Paths are case insensitive, slash normalized, and dot segments resolved. Relative,
device, stream and trailing-dot/space spellings are refused for implicit saves.

Forced compilation validates the unique loaded PCB project and its physical member
identities before writing anything. Current members must exist and be listed in the
saved project. Obsolete Altium Document sections may remain on disk; they never become
save targets. ActiveBOM virtual members are explicitly skipped. Unresolved/unsaved or
duplicate member identities block preparation. Dirty shared schematic members require
an explicit exact save because another project's state is also affected.

Only dirty `.SchDoc` members are saved. Dirtiness includes native Modified and the
bridge's exact-path edit records. Each save rechecks its document and membership and
uses `App_SaveDocument` with an explicit full path. Clean/closed members and every PCB,
library and standalone document are excluded. The project file is not saved: its native
save can cascade to PCB/library members. Unsaved membership/options must first be saved
with an explicitly requested project save. Saving disabled blocks only when target
schematic saves are required; a clean project can still compile.

`force_recompile=true` on net/connectivity and native component-info handlers uses the
same helper. Failures stop those handlers before reading a supposedly refreshed netlist.
Success adds `compile_save` with `status`, `project_path`, `scope`, `attempted`, `saved`,
`skipped` and `failed`; `skipped`/`failed` contain `file_path` and `reason` objects.
Errors `COMPILE_SCOPE_BLOCKED`, `COMPILE_SAVE_FAILED` and `COMPILE_FAILED` carry the same
report in bridge error details. Earlier successful saves are retained if a later save
fails. No rollback or discard is performed. A file can have changed even when its save
is unconfirmed (native file-age granularity is two seconds); do not infer zero writes
from an error. There is no automatic retry of an unconfirmed save.

Compilation runs only after all required saves are confirmed. Nothing is saved after
the native compile: compile-induced metadata can remain dirty in memory. `recompiled`
means the compile call returned, not ERC-clean or independently verified connectivity.
The no-force read/compile/ERC/model paths do not acquire an implicit save pass.
`proj_find_component` has no force flag in its Python surface; its normal compile has
no workspace flush. Native `get_component_info` and its batch handler do support the
flag internally; Python component-info tools do not newly expose it in this change.

The cache remains one entry. Reuse requires both project identity and canonical path,
unchanged write serial, TTL, readable clean members and no native compile request.
Forced invalidation is target-specific; unknown-scope mutation commands still invalidate
conservatively. `compile_cached` describes only the requested project. `cache_reusable`
checks the same reuse conditions, and `dirty_state_unknown` distinguishes failed reads.

`app_save_all` and `proj_save_all` retain their explicitly global behavior. `proj_save`
and project-close-with-save still explicitly save the target project, including its PCB
where applicable. **Detach/stop now saves no design files.** Use an explicit exact save
or save-all before detaching when persistence is wanted. Edits remain in Altium and its
journal. Old stop count fields are optional; the new reply includes `edited_saved=0`,
`documents_saved=false`, `save_policy="explicit_only"`.

Canonical identity here is lexical full Windows path identity, not NTFS file-ID/hardlink
resolution. Native host behavior and filesystem aliases need the isolated acceptance
run described in the delivery's NATIVE_REPRO.md. Offline tests do not establish native
Altium persistence, compiler endpoints or host stability.
