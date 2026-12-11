# Agent instructions

These are the project rules for every coding assistant. GitHub Copilot and other tools that
follow the AGENTS.md convention load this file directly. Claude Code does not read
`AGENTS.md` on its own, so `CLAUDE.md` contains only an import of this file. Keep every rule
here: do not add rules to `CLAUDE.md` or create `.github/copilot-instructions.md`.

## Project

This project is a local agent that runs on demand on the user's own machine, with local Ollama models and no external AI services. Its features are the Hotmail invoice organizer and the Outlook monthly expense close.

The priorities are:

1. Security.
2. Human control.
3. Reproducible automation.
4. Privacy.
5. Auditability.

The project is a standalone repository; personal paths are defined in local configuration files excluded from Git.

## Evidence and clarification

- Do not assume missing facts, requirements, user intent, or the cause of a failure.
- Verify technical facts with the repository, tests, or direct runtime evidence before changing behavior or claiming success.
- If anything remains unclear or requires a user decision, ask the user first and wait for an answer before proceeding with the affected action.
- Never replace an unanswered question with an implicit default or an unverified assumption.

## Feature management and README

The local agent groups several features (for example, Hotmail invoices and the monthly expense close). The user's requests define what gets implemented; the `README.md` documents what has been requested and implemented, but it is not the source of truth and does not limit what the user can request.

### Start of each work session

- Before performing any task, ask the user which scope they want to work on.
- Offer as options the features listed in the README feature table, with their status, plus cross-cutting work (shared code, documentation that covers several features, assistant tooling or these instructions) and the option to create a new feature. The user may choose more than one.
- Do not read code in detail, edit files, install dependencies, or run automations until the user answers.
- Limit the work to the chosen scope. If a task requires touching something outside it, warn the user and ask for confirmation first.

### Declaring in the README and docs/

The documentation has two levels: `README.md` is the entry point and `docs/` holds the detail.

- `README.md`: what the project is, the feature table (name, short status, main command, link to its guide), quick start, the launcher command table, local data and privacy, and one short section per feature covering scope, configuration, usage and security restrictions, linking to its guide.
- `docs/<feature>.md` (today `docs/cierre-mensual.md` and `docs/facturas.md`): how it works, task guides, reference, and a single **Estado** section that separates what is verified with real data from what is pending or not validated.
- `docs/configuracion.md` holds installation and configuration; `docs/desarrollo.md` holds architecture, tests and assistant tooling.
- Keep the README and each feature's scope in sync both ways: every part of a feature's scope is described in its README section, and every README change reflects a real change of scope, commands, configuration or status.
- A code change needs a documentation update only when it changes behavior: what a feature does, its commands, its configuration, its security restrictions or its status. Refactors, tests and internal changes that keep the behavior need no documentation change.
- Structural exception: whenever a code change adds, removes, renames or moves a source or test directory, package or module, update the project tree and module lists in `docs/desarrollo.md` in the same change, even if behavior does not change.
- Document a behavior change in the same change that implements it: always in its guide in `docs/`, and in its README section when scope, commands, configuration or status change. A new feature gets its row in the feature table, its README section and its own guide.
- Write the documentation in Spanish, for the user and for someone reproducing the project on another Windows machine. Keep history out of it: document what the project does now.
- If the documentation describes something different from what the user is requesting now, the user's request prevails: implement it and update the documentation. If the request contradicts a security rule in these instructions, report the conflict before continuing.

## Preferred technologies

- Python 3.12.
- Playwright for Python, only for the dashboard tests. No feature drives a browser.
- Ollama for the local model.
- Microsoft Graph with MSAL for the monthly close Outlook mailbox, using only the read-only Mail.Read permission.
- Microsoft Graph with MSAL for the invoice mailbox, through the same Azure app registration as the monthly close with Mail.ReadWrite added, restricted in code to reading messages and moving approved ones. Alternatively, an invoice Gmail mailbox through the Gmail API with the `gmail.modify` scope and the same restriction: reads and the move of an approved message only.
- The Gmail API with `google-auth-oauthlib` (sign-in and token refresh only) for a monthly close Gmail mailbox, using only the read-only `gmail.readonly` scope.
- Tesseract (local) and `pypdfium2` for scanned PDF OCR.
- SQLite for local state, configuration, and auditing.
- A local web panel on 127.0.0.1 for review and approval (exact Host and Origin, per-run CSRF token, no external resources), in the style of the monthly close dashboard. No Tkinter.
- Only when the user starts a panel with `-Red`, the same panel is also served over HTTPS on this computer's private (RFC 1918) address, to paired devices only (`shared/lan_access.py`): a one-time code shown only in the terminal, an expiring `HttpOnly`/`Secure`/`SameSite=Strict` session, a certificate from a local authority name-constrained to private addresses, the same Host, Origin and CSRF checks for that address, and the paired device recorded with every change. Never listen on all interfaces or on a non-private address, and never serve anything to an unpaired device beyond the pairing page.
- Pytest for tests.

Do not add unnecessary dependencies without a clear reason.

## Architecture

```text
src/
  shared/             helpers every feature uses: storage.py (local data folder),
                      local_model.py (Ollama client), run_log.py (per-run logs),
                      local_panel.py (security checks every local web panel inherits),
                      pdf_errors.py (what pypdf raises on a damaged PDF),
                      pdf_text.py (text of a PDF within a time limit),
                      prompts.py (model prompts loaded from each feature's prompts/ folder),
                      gmail_auth.py (Google sign-in and token refresh, scope as a parameter),
                      mail_api.py (URL checks, waits and Gmail parts both mailbox clients share),
                      diagnosis.py (the "what is missing" message format every check-config uses),
                      lan_access.py (opt-in HTTPS access for paired devices of the home network),
                      config.py (configuracion.yaml and secretos.yaml, and the view each feature reads)
  mail_invoices/      Hotmail invoices
  monthly_close/      monthly close through Microsoft Graph (Outlook) and the Gmail API
tests/
  conftest.py         points every test at a temporary data folder
  shared/
  mail_invoices/
  monthly_close/
scripts/
  agente-local.ps1    single launcher for both features
docs/                 configuration, one guide per feature, and development
config/               templates only; personal files are ignored by Git
.local/               all local data and configuration, ignored by Git
```

Code used by more than one feature lives in `src/shared/`, never inside one feature's
package; it must not depend on any feature. Each feature keeps its own data, state and
Ollama usage; keep these separated within a feature:

- Mailbox access (Microsoft Graph for invoices; Microsoft Graph and the Gmail API for the monthly close).
- Ollama integration.
- Approval interface.
- Persistence and auditing.
- Configuration.

## Mandatory rules

- Never perform a destructive or irreversible action (write to a workbook, move a message) without explicit human approval.
- Do not store passwords, tokens, or cookies in source code.
- Do not ask the user for credentials through the agent.
- Request only the mailbox API permissions a feature needs (monthly close: Microsoft Graph `Mail.Read` and Gmail `gmail.readonly`; invoices: Microsoft Graph `Mail.ReadWrite` or Gmail `gmail.modify`). Both features use one Azure app, by the user's decision, so its tokens may carry `Mail.ReadWrite` for either feature: each client must therefore enforce its own allow-list of operations in code (monthly close: GET only; invoices, Graph or Gmail: reads and the move action only; never delete, trash, send, flag, mark as read or create folders or labels), and each feature keeps its own token cache. Keep token caches and OAuth client files out of Git (they live in `.local/`). Send Graph tokens only to graph.microsoft.com and Gmail tokens only to gmail.googleapis.com, apart from the provider's own sign-in and token-refresh endpoints.
- Stop on MFA, captcha, unexpected authentication, or unrecognized screens.
- Do not allow the model direct access to the terminal, disk, or network.
- Do not execute code generated by the model.
- Do not store unnecessary message content.
- Stop all activity on any failure or an ambiguous selector. The only exceptions are the recoverable monthly close case below and a damaged invoice attachment, which is reported on its own message for review while the batch goes on.
- Recoverable case, monthly close only: after the single local correction fails literal-evidence validation (including a correction that changes other fields or drops movements), persist the notice metadata as a visible extraction-review item and continue scanning. Never import the invalid proposal or mark that notice processed; keep coverage partial and retry on the next scan. A notice that states money left the account but yields no movement is queued the same way, never dropped, and so is a notice too long for the model's context window (Ollama is asked never to truncate a prompt and refuses it instead). A notice whose own content cannot be read (damaged MIME, a missing or ambiguous header, no valid subject or text) or whose extraction fails any other validation is queued the same way: whoever can send a message must not be able to stop every run. For the same reason, a bank statement that cannot be read exactly (damaged or oversized PDF, wrong password, unknown layout) is left out whole, never partially imported, and queued as a visible item that keeps its month unreconciled; the same happens to a statement whose own sender is not verified (DMARC) when it also arrives in another owner's mailbox or its owner has no statement password; a missing password for a verified statement, the same verified statement in two owners' mailboxes, and any mailbox failure while reading statements still stop. A notice or statement whose provider's DMARC result is not a pass for the sender's domain is never dropped: it is imported, its movements are marked and stay pending, and no rule or automatic decision applies to them; nor does it cause the automatic decision of another movement. Of an unverified statement only the movements are kept, never its balance, card or period. An Ollama failure while suggesting the category of a purchase (from a statement or a notice) keeps the extractor's or the default category, warns once, and the import continues; the category is only a proposal and nothing is decided. Any other failure still stops all activity: session, Microsoft Graph or Gmail, Ollama, the listing or coverage of the mailbox, and a notice without a valid list date. `evaluate-model` only reads and scores: a case that fails validation counts as an `error` outcome and the evaluation continues; an Ollama failure still stops it. `invoices-evaluate-model` also only reads and scores: a value not found in the text counts as discarded and the evaluation continues; an invalid case file or an Ollama failure stops it.
- Record who approved a change and when.

## Browser automation rules

No feature drives a browser today: invoices moved to Microsoft Graph. These rules apply if a future feature does.

- Prefer Playwright over a visual agent.
- Use a persistent browser profile separate from the user's usual one.
- Use event- or element-based waits rather than fixed delays.
- Write selectors in a stable, centralized way.
- Detect web application version changes and fail without acting.

## Local model integration

- Communicate with Ollama through an isolated client.
- Configure the model and its parameters from local configuration.
- Do not use external tools inside Ollama.
- Build context exclusively from data explicitly supplied by the user or read from authorized sources.
- Tell the model not to invent information.
- Treat all model output as untrusted text; validate it against the source before using it.
- When a notice has a fixed wording (for example a card payment), prefer reading it with a deterministic parser over asking the model.

## Privacy and auditing

- Minimize retained data.
- Keep only what auditing requires.
- Avoid logs with full content unless necessary.
- Allow manual deletion of temporary records.
- Never commit personal configuration, workbooks, invoices, browser profiles or databases.

## Local data

- All local data and configuration lives in `.local/` inside the project: the configuration of both features in `.local/configuracion.yaml` (shared `ollama` and `microsoft` sections, plus `monthly_close` and `invoices`), the statement passwords alone in `.local/secretos.yaml`, and each feature's data in `.local/MonthlyCloseAgent` and `.local/MailInvoiceAgent`. `shared/config.py` reads both files. Git ignores them; never stage, commit, or copy them into tracked files, and never print the secrets file.
- `shared.storage.data_root()` resolves that folder; `AGENTE_LOCAL_DATA` overrides it. Do not hardcode other locations.
- `.local/` holds real financial records and Microsoft and Google session tokens. Read it only when the task requires it, never print message bodies, tokens or cookies, and back up a database before changing it outside the normal commands.
- Tests must never read or write `.local/`: `tests/conftest.py` redirects them to a temporary folder.

## Commands and structure

- Keep configuration files out of the source code.
- Provide clear scripts for setup, execution, and testing.
- Keep the Windows installation instructions in `docs/configuracion.md` up to date.
- Setup: `.\scripts\bootstrap.ps1`. Tests: `.\.venv\Scripts\python.exe -m pytest` (a feature: `... -m pytest tests\monthly_close`).
- Run: `.\scripts\agente-local.ps1 <command>`; the launcher table in the README lists the commands and which ones use Ollama.
- The shell is Windows PowerShell 5.1: no `&&`, and `$PSScriptRoot` is empty while parameter defaults are evaluated under `-File`.

## Assistant tooling

### Project skills

The shared project skills live only in `.claude/skills/`, which both GitHub
Copilot and Claude Code read. Choose and load the single best-matching skill
before starting a task when one applies; do not load unrelated skills. If a task
has distinct needs that match multiple skills, use one primary skill and only
the additional skill needed for the separate need. Do not force a skill when
none fits.

| Skill | Use for |
|---|---|
| [agent-browser](.claude/skills/agent-browser/SKILL.md) | Checking a change to a local panel (`dashboard.html`, `review.html`) in a real browser before its pull request: clicks, phone width, both themes and screenshots, on `127.0.0.1` with synthetic data. Follow the browser automation rules; never automate a mailbox through a browser. |
| [documentation-writer](.claude/skills/documentation-writer/SKILL.md) | Writing or restructuring the README and `docs/` with the Diátaxis types (tutorial, how-to, reference, explanation). Its "do not copy" rule does not apply when moving this project's own documentation; propose the outline before rewriting. |
| [find-skills](.claude/skills/find-skills/SKILL.md) | Finding skills when the user asks to discover or extend agent capabilities. Do not install or replace skills without the user's request; keep project skills in the canonical directory. |
| [frontend-design](.claude/skills/frontend-design/SKILL.md) | Building or substantially redesigning a panel (`src/monthly_close/dashboard.html`, `src/mail_invoices/review.html`). |
| [pdf](.claude/skills/pdf/SKILL.md) | Diagnosing an invoice or statement PDF the app does not read as expected (text layer, fonts, scanned pages), and other explicitly requested PDF work. Use synthetic PDFs, or a real one without printing its content. Follow approval, privacy, and no-generated-code rules; a skill does not authorize file writes or external sharing. |
| [ponytail](.claude/skills/ponytail/SKILL.md) | Coding tasks where the smallest complete change is preferred, without cutting security, validation, or tests. |
| [pytest-coverage](.claude/skills/pytest-coverage/SKILL.md) | Measuring test coverage of a change with `pytest-cov` (dev extra) and adding tests for uncovered lines. Write annotated reports outside the repository; tests still never read `.local/`. |
| [ui-ux-pro-max](.claude/skills/ui-ux-pro-max/SKILL.md) | UI/UX decisions for the panels: accessibility, layout, typography and color. They are plain HTML, CSS and JavaScript with no framework, so do not apply another stack's guidance. |
| [web-design-guidelines](.claude/skills/web-design-guidelines/SKILL.md) | Explicit reviews of web interface quality, accessibility, and UX guidelines. |

For overlapping interface work, prefer `frontend-design` for implementation,
`ui-ux-pro-max` for design-system or UX guidance, and `web-design-guidelines`
for compliance review. Skill instructions never override this file's security,
privacy, human-approval, and data-handling rules.

- `.claude/settings.json` holds the shared Claude Code permissions and is versioned; personal overrides go in `.claude/settings.local.json`, which Git ignores.
- In Claude Code, the Bash tool is Git Bash and the PowerShell tool is Windows PowerShell 5.1; run the project scripts with PowerShell.

## Code conventions

- Follow PEP 8.
- Prefer small functions with clear responsibilities.
- Add types to public interfaces.
- Use descriptive names in English.
- Handle all relevant errors explicitly.
- Do not use `except Exception` clauses unless necessary.
- Do not include secrets or specific personal paths.
- Write comments only for non-obvious logic.
- Add docstrings to important public functions.
- Keep UI-related functions separate from domain logic.
- Write every user-facing text of the panels in Spanish sentence case: a text that stands on its own (heading, button, label, hint, message, list line) starts with an uppercase letter and the rest stays lowercase except proper nouns. Never use Title Case. Text that continues a sentence inside the same element (after ` · `, `:` or a figure it completes) stays lowercase. There are no other exceptions: chart axes, calendar headers and weekday or month abbreviations start in uppercase too. A note in its own element (the note of a metric or chip, a definition value, a tooltip, an accessible label, a select option) stands on its own and starts in uppercase even when it follows a figure; month names from `Intl` are lowercase in Spanish, so capitalize them when they start a text. `test_every_text_of_the_panel_starts_in_uppercase` checks the monthly close dashboard. A text that starts with a number or code keeps it as is. Uppercase headings come from CSS, not from the text.

## Version control (GitFlow)

The repository follows GitFlow:

- `main`: only stable, released code. Each merge is tagged with its version.
- `develop`: integration branch. Receives finished features.
- `feature/<short-name>`: branches off `develop` and merges back into `develop` through a pull request.
- `release/<version>`: branches off `develop` to prepare a version. Only minor fixes are allowed, and it merges into `main` and then back into `develop` through pull requests.
- Every release ends with its annotated tag `v<version>` ("Release <version>") on the merge into `main` and a GitHub release for that tag, created with `gh release create v<version> --verify-tag --notes-file <file>` and marked as latest. A tag alone does not show up as a release on GitHub. Write the notes in Spanish, grouped by feature with the pull request numbers, ending with the validation and what is pending, as in the previous releases.
- `hotfix/<short-name>`: branches off `main` to fix urgent production bugs. It merges into `main` and then into `develop` through pull requests.

Rules:

- Do not commit directly to `main` or `develop`, except for the repository's initial setup.
- Every change to `main` or `develop` goes through a pull request. Open it with `gh pr create` against the correct base (`develop` for features, `main` for releases and hotfixes).
- Group related implementation and controlled-test fixes into a coherent feature before proposing a pull request; do not open a new pull request for every small adjustment.
- Before creating a pull request, summarize the completed changes, actual validation results, and any unverified behavior, then ask the user whether it is time to open it. Create it only after explicit confirmation, with tested changes ready to version.
- Write pull request descriptions to a Markdown file and pass it with `gh pr create` or `gh pr edit` using `--body-file`. Do not pass multiline Markdown through a PowerShell-quoted `--body` argument, because escaping can corrupt line breaks and backtick-delimited text.
- Do not merge a pull request without the user's approval.
- Merge with `gh pr merge <number> --merge --delete-branch`, so the remote branch is deleted with the merge. The repository also has GitHub's automatic deletion of head branches enabled (`delete_branch_on_merge`); keep it on. A release or hotfix branch merges twice: open its pull request into `develop` before merging the one into `main`, merge the one into `main` without `--delete-branch`, and if GitHub deleted the branch anyway, push it again from the local branch before merging into `develop`.
- After confirming a merge into `develop`, always fetch with `--prune`, switch to `develop` (if the worktree is clean) and fast-forward it to `origin/develop`, then clean up local feature branches whose tips are ancestors of the updated `origin/develop`, including the branch you were on. Use `git branch -d`, never force deletion. Preserve `main`, `develop`, branches checked out in other worktrees, and any branch with unmerged commits. If the worktree is not clean or deletion is refused, report it and leave the branch intact. Delete with `git push origin --delete <branch>` any remote feature branch that is already merged into `origin/develop` and still exists.
- Keep each commit focused on one coherent change. Use Conventional Commits alongside GitFlow: `<type>(<scope>): <description>`, with a descriptive Spanish description in the imperative mood. Use `feat` for new behavior, `fix` for bug fixes, `refactor` for behavior-preserving restructuring, `test` for tests only, `docs` for documentation or agent instructions, and `chore` for maintenance. GitFlow governs branches and merges; Conventional Commits governs commit messages. Do not rewrite previous commits merely to rename them unless explicitly requested.
- Run `pytest` before merging a feature.
- Commit messages include the `Co-authored-by` trailer of the assistant that made the change (Copilot or Claude), unless the user asks for it to be omitted.
- After every successful commit, always push the current GitFlow branch to `origin`; use `git push -u origin <branch>` if it has no upstream. Verify the remote branch matches local HEAD. If the push fails, report the error and leave the commit intact; never force-push to bypass rejection. Pushing does not authorize creating or merging a pull request.
- Do not rewrite history on shared branches (`main`, `develop`) or use `push --force` on them.

## Tests

Before finishing any significant change, run the smallest relevant test.

Tests must demonstrate:

- That nothing is written or moved without approval.
- That the approved data matches the data written.
- That the agent stops on UI, session and mailbox errors.
- That code generated by the model is not executed.
