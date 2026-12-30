# Distill Hook

A small, standalone command-output distiller for Codex. It uses a Codex `PreToolUse` hook to wrap selected noisy shell commands **before execution**, captures the command's stdout/stderr locally, returns a compact deterministic view to the model, and stores the original output for explicit recovery.

This project is an independent implementation focused only on command-output distillation. It does not require Repowise indexing, MCP, graph/PageRank data, a dashboard, or a server.

## How it works

```text
Codex proposes: sh ./gradlew test
        │
        ▼
PreToolUse hook
        │ updatedInput.command
        ▼
/absolute/path/to/distill-hook run-encoded <opaque-command>
        │
        ├─ runs the original command through the original shell dialect
        ├─ captures stdout + stderr in one stream
        ├─ selects a deterministic structural filter
        ├─ stores the full raw bytes in SQLite when compaction is useful
        └─ prints only the compact view + recovery marker
        │
        ▼
Codex receives the compact text as the normal shell tool result
```

The wrapped command's exit code is preserved. If classification, filtering, storage, or distillation fails, the original captured output is returned instead.

# Install and connect to Codex Desktop

The recommended end-user installation uses **pipx**. You do not need to clone this repository, create a virtual environment, or activate a venv manually.

The current ChatGPT desktop app includes **Codex** as a separate view. OpenAI's desktop guidance is available here: <https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex>.

## 1. Install pipx

### macOS

If you use Homebrew:

```bash
brew install pipx
pipx ensurepath
exec zsh
```

You only need to install pipx once.

## 2. Install Distill Hook from GitHub

```bash
pipx install git+https://github.com/flsrg/Distill-hook.git
```

Verify that the CLI is available:

```bash
distill-hook --help
which distill-hook
```

`which distill-hook` should return an absolute path, for example:

```text
/Users/you/.local/bin/distill-hook
```

If the command is not found after installing with pipx, run:

```bash
pipx ensurepath
exec zsh
```

and try again.

## 3. Register the hook with Codex

Run:

```bash
distill-hook install-hook
```

The installer:

- creates or updates `${CODEX_HOME:-$HOME/.codex}/hooks.json`;
- preserves unrelated existing hooks;
- registers a `PreToolUse` handler for supported shell tools;
- resolves the installed `distill-hook` executable to an **absolute path** so the desktop app does not depend on your interactive shell's `PATH`;
- stores the resolved executable in `${CODEX_HOME:-$HOME/.codex}/distill-hook/config.json` so rewritten commands reuse the same absolute path.

If `CODEX_HOME` is set, both generated files are written beneath that directory. Otherwise Codex uses `$HOME/.codex`.

For verification commands, resolve the effective Codex directory once:

```bash
CODEX_DIR="${CODEX_HOME:-$HOME/.codex}"
```

Then inspect the generated files:

```bash
cat "$CODEX_DIR/hooks.json"
cat "$CODEX_DIR/distill-hook/config.json"
```

The hook command in `hooks.json` should contain an absolute executable path, conceptually:

```json
{
  "type": "command",
  "command": "/Users/you/.local/bin/distill-hook codex-hook",
  "timeout": 5,
  "statusMessage": "Checking output distillation..."
}
```

The config should also contain the resolved executable:

```json
{
  "allow_default_mode": false,
  "executable": "/Users/you/.local/bin/distill-hook"
}
```

## 4. Restart the desktop app

Fully quit the ChatGPT desktop app and reopen it so Codex reloads hook configuration.

On desktop:

1. Open ChatGPT and sign in.
2. Select **Codex** from the top-left menu.
3. Open a local folder or Git repository.
4. Start a local Codex task normally.

## 5. Choose the permission behavior

### Safe mode — default

A fresh installation uses:

```bash
distill-hook install-hook
```

In safe mode, Distill Hook rewrites commands only when the incoming Codex permission mode is already `dontAsk` or `bypassPermissions`.

This is intentionally conservative because Codex currently requires a `PreToolUse` hook that returns `updatedInput` to also return an `allow` permission decision.

**Important:** safe mode is the default for a fresh configuration, but a previous default-mode opt-in is persistent. If `allow_default_mode` is already `true`, running `distill-hook install-hook` without `--allow-default-mode` does **not** turn it back off. See **Return to safe mode** below.

### Normal/default Codex approval mode — explicit opt-in

If the hook is installed correctly but does not trigger in your normal Codex session, and you explicitly accept the approval-flow tradeoff, enable default-mode rewriting with:

```bash
distill-hook install-hook --allow-default-mode
```

Then verify:

```bash
CODEX_DIR="${CODEX_HOME:-$HOME/.codex}"
cat "$CODEX_DIR/distill-hook/config.json"
```

You should see:

```json
{
  "allow_default_mode": true,
  "executable": "/absolute/path/to/distill-hook"
}
```

Use this option deliberately: when Distill Hook mutates a tool input, it returns an `allow` decision for that rewritten command.

Once enabled, this opt-in remains enabled across later `install-hook` runs, including flagless reinstalls and updates.

### Return to safe mode

There is currently no `install-hook` flag that resets an existing `allow_default_mode: true` value. To return to safe mode:

1. Resolve the effective Codex directory:

   ```bash
   CODEX_DIR="${CODEX_HOME:-$HOME/.codex}"
   ```

2. Open `$CODEX_DIR/distill-hook/config.json` and change:

   ```json
   "allow_default_mode": true
   ```

   to:

   ```json
   "allow_default_mode": false
   ```

3. If you previously set the `DISTILL_HOOK_ALLOW_DEFAULT_MODE` environment variable, unset or remove that override as well, because it takes precedence over the config file.
4. Run `distill-hook install-hook` again if you also want to refresh the stored executable path.
5. Fully quit and reopen the ChatGPT desktop app.

Verify that the config now contains `"allow_default_mode": false` before assuming safe mode is restored.

# Verify that distillation is working

A successful end-to-end run has three visible signs.

## 1. Codex runs the absolute wrapper

For example, an Android/Gradle command may appear as:

```text
Ran /Users/you/.local/bin/distill-hook run-encoded --shell-kind bash --shell-path ...
```

This proves the `PreToolUse` hook fired and rewrote the original command through the installed Distill Hook executable.

## 2. Noisy output is compacted

A large Gradle result may contain a structural omission placeholder such as:

```text
> Task :app:preBuild UP-TO-DATE
> Task :data:preBuild UP-TO-DATE
... 120 build lines omitted ...
> Task :app:test

BUILD SUCCESSFUL in 37s
108 actionable tasks: 108 executed
```

Failure output keeps relevant error neighborhoods and the final build/test summary instead of blindly truncating the tail.

## 3. A recovery marker appears

A distilled result ends with a marker similar to:

```text
[distill#36c4a0716336c4e0: 131 lines omitted (~1315 tokens); restore: distill-hook expand 36c4a0716336c4e0]
```

That marker confirms that compaction was useful and that the original raw output was stored for recovery.

## Recommended Android/Gradle smoke test

In a Gradle project, ask Codex to run the complete JVM test suite. A useful explicit test is:

```bash
sh ./gradlew test --rerun-tasks
```

Simple shell-launched Gradle forms such as `sh ./gradlew ...` and `bash ./gradlew ...` are supported. Shell-program forms such as `sh -c ...` or `bash -lc ...`, arbitrary command chains, pipelines, and redirects remain intentionally excluded.

On macOS and Linux, the wrapper can also be an absolute path ending in `/gradlew`. Quote the whole path when it contains spaces, or escape the spaces with a backslash. Distill passes the original path and arguments to the shell unchanged.

```sh
/tmp/worktree/UA-android/gradlew -p /tmp/worktree/UA-android :application:testDevDebugUnitTest --console plain
sh "/tmp/Android Client/gradlew" -p "/tmp/Android Client" :app:assembleDebug
```

If the run is large enough to benefit from compaction, you should see the absolute `distill-hook run-encoded` wrapper plus a `[distill#...]` recovery marker.

### Android projects

Run one build or check per tool call. The wrapper captures both output streams, preserves the exit status and saves the complete log when it shortens the output. An agent can use any of these standalone examples in a project with an Android build under `UA-android/`.

```sh
JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home" ./UA-android/gradlew -p UA-android :application:compileDevDebugKotlin --console plain

export JAVA_HOME="/opt/jdk 21" && ./gradlew :app:testDebugUnitTest --tests 'example.PaymentTest'

JAVA_HOME="$(sed -n 's/^java\.home=//p' UA-android/.gradle/config.properties)" ./UA-android/gradlew -p UA-android :application:testDevDebugUnitTest --tests 'example.PaymentTest'

./UA-android/ktlint.jar --relative src/Example.kt
```

The property lookup assumes a plain `java.home` path in the local Gradle configuration file. The exact lookup above is the only supported command substitution.

In `sh`, `bash` and `zsh`, a Gradle or ktlint invocation can follow a sequence of simple assignments and `export` statements separated by semicolons, `&&` or newlines. Values can contain literal paths and simple references such as `$HOME` or `${D}`. A quoted wrapper path may start with a variable assigned in the same command.

```sh
export JAVA_HOME="$(sed -n 's/^java\.home=//p' UA-android/.gradle/config.properties)"; D=/tmp/check; W=$D/tree; SDK=$HOME/Library/Android/sdk; ./UA-android/gradlew -p UA-android :application:compileDevDebugKotlin

D="$PWD"; export JAVA_HOME="/opt/jdk 21" && "$D/UA-android/gradlew" -p "$D/UA-android" :application:testDevDebugUnitTest --tests 'example.PaymentTest'

m=app/src/main; t=app/src/test; JAVA_HOME="$(sed -n 's/^java\.home=//p' UA-android/.gradle/config.properties)" ./UA-android/gradlew -p UA-android :application:compileDevDebugKotlin
```

Distill runs the assignment list and the build together so local variables keep their original scope. A final inline `JAVA_HOME=...` applies to that invocation only. Distill uses the final build command to select the filter and omits the setup values from the saved command. Arbitrary programs, pipelines and redirects still pass through without rewriting.

### Gradle in Docker

For POSIX shells the hook recognizes a foreground `docker run` or `docker exec` with Gradle as the container command. It executes the original command unchanged. Only the Gradle portion is used for filtering and saved command metadata. The full log may still contain values printed by the build.

```sh
docker run --rm --platform linux/amd64 --network none \
  --volume "$PWD:/workspace" --volume android-screenshot-gradle:/opt/gradle-home \
  --volume android-screenshot-maven:/root/.m2 --workdir /workspace/UA-android \
  android-screenshot:local ./gradlew :uikit:compileDebugKotlin --offline --console plain

docker exec -w /workspace builder ./gradlew :app:testDebugUnitTest
```

Use `"$PWD:/workspace"` for a bind mount. Unknown Docker options, detached or interactive sessions, entrypoint overrides, shell programs such as `sh -c`, and command substitutions in Docker arguments pass through. The usual Gradle exclusions, including continuous builds and report tasks, still apply.

#### Optional project helpers

For projects that define a Docker function before running a single build, a user can register a reviewed setup in `$CODEX_HOME/distill-hook/docker-gradle.json` (default `~/.codex/distill-hook/docker-gradle.json`). The file is optional. Each key is the lowercase SHA-256 digest of the exact UTF-8 setup block, excluding the final invocation and trailing newlines. Review the full block before registering it. A matching setup can run under the hook's normal permission settings.

```json
{
  "<digest of the reviewed function setup>": {
    "commands": ["snapshots offline verify"],
    "source": "docs/build.md"
  },
  "<digest of a reviewed image check>": {
    "commands": ["docker run"]
  }
}
```

The last line must begin with a registered prefix followed by Gradle arguments. Use `docker run` for a direct Docker command following an image check. The hook still checks that command's options, image and executable.

The optional `source` field also permits a matching guide loader of the exact form `eval "$(sed -n '12,/^}/p' docs/build.md)" || exit 1` on the preceding line. The starting line may vary. Distill reads the specified block within the working directory and checks its digest before wrapping. It embeds that verified text in a shell group with the same failure guard. The hook runs neither `sed` nor `eval` to inspect the guide. A changed block or an unregistered invocation passes through.

The Gradle summary keeps requested task outcomes, build and test summaries, compiler diagnostics, failure context, report locations and a sample of warnings. Check the actual test report for execution counts, especially with `UP-TO-DATE`, `FROM-CACHE`, `SKIPPED` and `NO-SOURCE`. Continuous builds and common report tasks such as `dependencies` and `tasks` pass through. The ktlint summary samples findings per file and keeps the rule totals. Use `expand` to inspect all findings.

### Local statistics

```sh
distill-hook stats
distill-hook stats --json
```

Counters live in the same SQLite database as the saved outputs. The statistics table holds only aggregate counts by stage, filter and reason, plus estimated token totals. It contains no command strings, paths or logs. Set `DISTILL_HOOK_STATS=0` in the hook environment to disable recording. Counters begin with the first run of this version and survive log pruning. Writes are best-effort, including when SQLite is busy.

- `wrapped` and `skipped` describe decisions before execution. Common skip reasons include `redirection`, `pipeline`, `substitution`, `permission_mode` and `unsupported`.
- `compacted` and `passthrough` describe the wrapper's output after execution. Short results and results with low savings are returned unchanged. An interrupted wrapper may have no output record.
- Count the two stages separately. Token estimates use four characters per token. They cover captured wrapper output only.

The installed hook matches shell calls. It does not intercept MCP responses. Codex [hook documentation](https://learn.chatgpt.com/docs/hooks) currently lists `updatedMCPToolOutput` as unsupported. Select relevant fields at the MCP call site.

# Restore omitted output

Use the reference from the marker:

```bash
distill-hook expand 36c4a0716336c4e0
```

The omission database defaults to:

```text
~/.codex/distill-hook/omissions.db
```

Stored entries are kept for seven days and the compressed store is capped at roughly 50 MiB. Set `DISTILL_HOOK_STORE` to override the database path.

# Update or reinstall

To replace an existing pipx installation with the latest `main` branch:

```bash
pipx install --force git+https://github.com/flsrg/Distill-hook.git
```

Then run the installer again so the executable path and config are refreshed:

```bash
distill-hook install-hook
```

**A flagless reinstall does not disable a previous default-mode opt-in.** If `${CODEX_HOME:-$HOME/.codex}/distill-hook/config.json` already contains `"allow_default_mode": true`, the installer preserves that value. You do not need to pass `--allow-default-mode` again to keep it enabled.

If you want to disable the opt-in and return to safe mode, follow the **Return to safe mode** procedure above; simply omitting the flag is not sufficient.

Finally, fully quit and reopen the ChatGPT desktop app.

# Troubleshooting

## `distill-hook: command not found`

Run:

```bash
pipx ensurepath
exec zsh
which distill-hook
```

If `which distill-hook` still returns nothing, inspect:

```bash
pipx list
```

and reinstall the package.

## Hook is installed but Codex does not show `run-encoded`

Check:

```bash
CODEX_DIR="${CODEX_HOME:-$HOME/.codex}"
cat "$CODEX_DIR/hooks.json"
cat "$CODEX_DIR/distill-hook/config.json"
```

Common reasons:

- Codex is running in normal/default permission mode while `allow_default_mode` is `false`;
- the desktop app was not restarted after hook installation;
- the proposed command is unsupported;
- the command contains a chain, pipeline, redirect, command substitution, multiline shell program, or another intentionally excluded shell shape.

## `run-encoded` appears but there is no `[distill#...]` marker

This can be normal. Distill Hook returns raw output when:

- the output is too small;
- the selected filter cannot reduce it meaningfully;
- compaction would not save enough tokens;
- filtering or storage fails and the engine falls open to the original output.

## Verify the stored executable path

The executable in these locations should agree:

```bash
CODEX_DIR="${CODEX_HOME:-$HOME/.codex}"
which distill-hook
cat "$CODEX_DIR/hooks.json"
cat "$CODEX_DIR/distill-hook/config.json"
```

If they do not, rerun:

```bash
distill-hook install-hook
```

and restart the desktop app.

# Supported command families

- **tests:** pytest, Jest, Vitest, Cargo/nextest, Go test, npm/pnpm/yarn test
- **Git:** status, log, diff, `gh pr diff`
- **Android:** Gradle, Gradle Wrapper, ktlint and executable ktlint JARs
- **lint/build:** Ruff, ESLint, mypy, pyright, tsc, Cargo build/check/clippy, npm/pnpm/yarn build, make/CMake, Maven, Docker build, Terraform plan
- **search/listing:** rg, grep, safe find/fd, ls/tree
- **logs:** docker logs, kubectl logs, journalctl, common `.log`/tail reads

The hook intentionally ignores unknown commands, arbitrary chains, pipelines, redirects, shell substitutions, multiline programs, long-running follow/watch modes, and mutating `find` actions. Narrow exceptions cover the Android setup above and a read-only `sed -n 'N,Mp' file &&` prefix.

# Safety model

- **Pre-execution interception:** raw noisy output does not need to enter model context first.
- **Fail open:** unsupported commands and internal failures leave the original tool call/output intact.
- **Conservative rewrite grammar:** only a recognized command with an optional supported prefix can be wrapped.
- **Approval-aware default:** normal/default approval mode is not rewritten unless the user explicitly opts in.
- **Reversible:** raw bytes are stored before a recovery marker is emitted.
- **Net-positive only:** compaction is returned only when it saves a meaningful amount.
- **Exit code preserved:** the wrapper exits with the original command's code.
- **No LLM in the distiller:** filters are deterministic parsers/heuristics.

# Development / contributing

The pipx flow above is for normal users. For repository development, use a local virtual environment instead:

```bash
git clone https://github.com/flsrg/Distill-hook.git
cd Distill-hook
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[test]"
python -m pytest -q
```

Do not use the development venv as the normal Codex Desktop installation path; the pipx installation is simpler and gives the hook a stable user-level executable.
