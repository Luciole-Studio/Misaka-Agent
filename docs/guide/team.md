# The team

MISAKA has two kinds of agent. **Last Order** is the coordinator: she frames questions with you,
plans, assigns work, reads what comes back and writes the conclusions. The **Sisters** are
specialists: each takes an assignment, chooses her own methods, does the work and reports back.
You create the Sisters; Last Order comes with the install.

## Creating and removing Sisters

```sh
misaka create 10032 --desc "History and social research: archives, periodicals, oral history"
misaka create 10036 --desc "Econometrics and causal identification" --model PROVIDER/MODEL --thinking high
misaka remove 10036
```

In a terminal, `misaka create` asks for whatever you leave out: the ID, her specialty, a model of
her own and her thinking level (Enter on the last two keeps the team's defaults).

- `--desc` is her specialty, written to her `DESCRIBE.md`.
- `--model` pins her model, as `provider/model` or a bare model ID. A bare ID offered by several
  providers is taken from your default provider; if that one lacks it, the command lists the
  candidates and stops.
- `--thinking` sets her default thinking level (`off` to `max`; see [Models](models.md#thinking-levels)).

In Last Order's window, `/create` does the same with menus. `misaka setup sisters` creates
Sisters from the setup wizard, numbering them from 10032.

`misaka remove` (or `/remove` in Last Order's window) deletes her profile after asking you
(`--yes`, or `/remove ID!`, skips the question). Her past cards, conversations and workspaces
stay. A Sister with unfinished cards can be removed once they are finished, reassigned or
deleted.

Two Sisters are enough to start, since one can red-team the other. Give them different
specialties: Last Order picks Sisters by fit, and a critic works best when she sees the question
from somewhere else.

### Windows profile permissions

Run setup, `misaka create`, and the Last Order window in a regular terminal for the Windows
account that uses the profiles. An elevated process shows the target directory and asks before
creating a Sister; if you confirm continuing there, MISAKA automatically grants read/write
access back to your Windows account so Explorer and Obsidian can open the profile.

If an older Sister folder cannot be opened in File Explorer or Obsidian, you do not need to
type manual system commands:

- **In Last Order's chat**: simply tell Last Order that the Sister folder cannot be opened, and
  confirm when she offers to run the built-in permission repair tool (click **Yes** if Windows
  shows a UAC prompt).
- **In a terminal**: run `misaka doctor --fix-permissions` (strictly scoped to your MISAKA home
  directory; triggers a standard Windows UAC confirmation if needed).

If you prefer manual inspection or repair via PowerShell and `icacls` (advanced fallback):

1. In **regular PowerShell**, run the following for one affected Sister. Replace `Ms.Katie`
   with her real name and use the configured folder if your Misaka home is elsewhere.

   ```powershell
   whoami /user
   $profileFolder = Join-Path $env:USERPROFILE '.misaka\profiles\sisters\Ms.Katie'
   $profileFolder
   Get-ChildItem -LiteralPath $profileFolder -ErrorAction Stop
   Get-Content -LiteralPath (Join-Path $profileFolder 'DESCRIBE.md') -TotalCount 1 -ErrorAction Stop
   ```

2. If access is denied, use **Properties → Security → Advanced → Effective Access** to
   check the account printed above. If it lacks access and you administer this directory,
   open administrator PowerShell, set `$profileFolder` to the **absolute path printed in
   step 1**, and set `$accountSid` to the **SID from step 1**. Check the directory and
   its existing entries before adding Modify permission on this Sister and her inheriting files.

   ```powershell
   $profileFolder = Read-Host 'Absolute path to the affected Sister directory'
   $accountSid = Read-Host 'SID of your regular Windows account'
   Get-Item -LiteralPath $profileFolder -ErrorAction Stop | Select-Object FullName, Attributes
   icacls.exe $profileFolder
   ```

   After confirming this is the intended directory (and not a link or junction), run:

   ```powershell
   icacls.exe $profileFolder /grant "*${accountSid}:(OI)(CI)M"
   ```

   This adds an entry and preserves the existing entries and owner. If an individual
   profile file still denies access, inspect that file's effective permissions; it may
   have inheritance disabled or an explicit deny. Keep the correction scoped to the
   affected object. [Microsoft's icacls reference](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/icacls)

3. Return to regular PowerShell and repeat the two read checks. Open the folder in
   Explorer and save an intended edit to the profile in your usual editor to verify
   that the same account can write.

## A Sister's profile

Each role is a folder in `~/.misaka/profiles/`: `last_order/` for Last Order, `sisters/<id>/` for
each Sister.

| File | What it does |
|---|---|
| `DESCRIBE.md` | Her specialty. Last Order reads it to decide who gets what. |
| `SOUL.md` | Her personality and voice, optional. It shapes how she talks and thinks; her duties stay the same. Last Order's is written on the first start, a Sister's when she is created; delete or empty it to go without. |
| `settings.json` | What is hers alone: her model (`defaultProvider` / `defaultModel`), `defaultThinkingLevel` and `web` overrides. |
| `mcp.json` | Her MCP servers, over the global ones. No other role connects them. |
| `credentials/mcp-auth.json` | The sign-ins of her own MCP servers (`/mcp` in her window). |
| `.env` | Keys that are hers, laid over the home's `.env`. |
| `skills/` | Skills only she sees. |
| `skill-bundles/` | Named sets of skills saved for her (`misaka bundles save`). |
| `subagents/` | Sub-agent types only she can start. |

In `DESCRIBE.md`, put a one-line routing summary in the YAML `description` property and
describe the Sister's expertise and suitable assignments in the Markdown body. Last Order
sees a short preview for each Sister. After saving an edit, ask Last Order to use
`misaka_sister_view` with the Sister's ID in the same conversation. Each call reads the current
description and up to 10,000 characters of the current body; when the result carries a
`next_offset`, pass that value back as the `offset` argument to read the next page.
Put instructions for how the Sister herself should behave in `SOUL.md`.

### Shared Sister cards

Last Order and the other Sisters see a short routing card derived from `DESCRIBE.md`.
By default, the card uses local extraction or a matching, previously verified cache.
Choose a provider and model under `misaka setup model` to enable automatic refresh.
Only `summary.model` selects this provider. A missing model keeps refresh local.

In `misaka setup sisters`, decline adding another Sister and choose card management.
Select an ID, choose whether its shared card may also use `SOUL.md`, and optionally
refresh the card immediately. The setup screen shows the source files and provider.
This permission is stored in the home's `summary.include_soul_for` list, empty by default.
An allowed model receives the selected profile text. A direct request to view an individual
profile can still read its current files. Active research keeps its phase's card stable
while honoring revocation, removing a role, or loss of access immediately.

On Windows, converting a GB18030 profile to UTF-8 keeps the displaced original in the
same folder as `.<filename>.pre-utf8-<id>.bak`. The backup can contain private profile text.

MCP servers are set in `mcp.json` files, in the `mcpServers` shape other MCP clients use. The home's
`~/.misaka/mcp.json` holds the global servers, which every role connects. Each role also has her own
in her folder -- Last Order's in `profiles/last_order/mcp.json`, a Sister's in
`profiles/sisters/<number>/mcp.json` -- whose entries replace global ones of the same name, or turn one
off for her alone (`{"enabled": false}`). One role never connects another's servers. A sub-agent a
Sister starts reaches the servers she does and no others; servers written inline in a sub-agent's
definition are not started:

```json
{"mcpServers": {"camofox": {"command": "npx", "args": ["-y", "camofox-mcp"]}}}
```

`misaka mcp add -g camofox -- npx -y camofox-mcp` writes the global file, `misaka mcp add camofox -- npx
-y camofox-mcp` Last Order's, and `misaka mcp --as 10032 add camofox -- npx -y camofox-mcp` Sister
10032's. `misaka mcp list` (with the same `--as`) checks that the servers she gets connect. `/mcp` in
her window lists them too, signs in to one, reconnects it, or turns it off, everywhere or for her alone.
A global server's sign-in serves every role; one of her own stays hers. The
[configuration reference](../reference/configuration.md#skills-and-mcp) lists every key.

A server starts with a small part of MISAKA's environment: `PATH`, `HOME`, the locale, the proxy
and certificate variables, the settings of npm, uv and pip (a registry mirror reaches `npx` and
`uvx`) and the like, never an API key or a registry's token. A key it needs goes in its `env`, where
`${NAME}` takes the value from the environment (or the home's `.env`); a server whose variable is not
set does not start, and its error names the variable:

```json
{"mcpServers": {"github": {"command": "npx", "args": ["-y", "github-mcp"], "env": {"GITHUB_TOKEN": "${GITHUB_TOKEN}"}}}}
```

What every role shares lives in the home: `~/.misaka/MISAKA.md` (the shared identity),
`~/.misaka/skills/`, `~/.misaka/subagents/` and `~/.misaka/mcp.json`. The [configuration reference](../reference/configuration.md)
has the full layout.

## How a prompt is put together

Every agent's system prompt is assembled in the same order, whether she is chatting with you,
working a card, or running inside a research run:

1. MISAKA's own opening: who the agents are and how the two roles relate.
2. `MISAKA.md`, the identity every role shares. MISAKA writes two lines into it on first use; the
   rest is yours. Put the conventions you want everyone to keep here.
3. The role's `SOUL.md`, if it has one.
4. The shared working agreement: stay within the agreed scope, report what was actually done,
   keep evidence, inference, interpretation and uncertainty apart, and the research and reasoning
   norms that go with them.
5. The role's charter, the coordinator's or the Sister's, which holds her duties whatever her
   `SOUL.md` says.
6. The tools available in this session, and the rules for using them.
7. Instructions: the first of `PROJECT.md`, `AGENTS.md` or `CLAUDE.md` found in the home, then in
   the project folder and each folder above it.
8. The working directory.
9. The index of skills she can use.

A research run adds a section of its own: orchestration rules for Last Order, working rules for
the Sisters.

## Choosing models

Each Sister can run on a different model, so a team can mix, say, a Claude coordinator with GPT
and Gemini specialists. In an agent's own window, `/model` and then Ctrl+S makes the highlighted
model hers; `misaka setup model` sets the team's default. [Models](models.md) covers signing in,
local models and thinking levels.

## Talking to one agent

- `/sister` lists the roles. In the panel, `/sister 10032` opens a conversation with Sister 10032
  in a pane beside you. In plain chat it switches this window to her (after asking;
  `/sister 10032!` skips the question), and `/sister last-order` switches back to a new Last Order
  conversation. The conversation you leave stays saved.
- `misaka chat --as 10032` starts a chat with her from the shell. Her conversations are kept per
  folder: `-c` continues the latest, `--pick` chooses one.
- `misaka dm 10032 "MESSAGE"` delivers a message to her **contact session**, a standing
  conversation for messages, and runs one turn there. Without a message it delivers what is
  already waiting for her. The contact session is the conversation named "Bot Chat" in her
  `dm` folder, as in Hermes: it cannot be renamed, and to start it afresh you delete it (the
  "All" tab of `/resume` or `misaka chat --pick`, Ctrl+D); her next message begins a new one.
  A conversation with a turn running or mail waiting is not deleted.

Agents message each other with the `SendMessage` tool, one recipient per message:

- **a name** inside a research run means that Sister's card on the sender's node (else in the
  run), and `last-order` the Last Order of the sender's node. Otherwise it reaches that role's
  session in the sender's panel space, or her contact session when she has none open there. If
  several are open, the sender is shown them and picks one;
- **a card ID** (`t_3cfb45`) reaches the session working that card. A card that has not started
  gets the message when it does. A finished card answers it in her own conversation -- through
  her window if it is still open, in a reopened one if not -- and stays finished: this is a
  consultation, not a new attempt. What she changes while answering is declared again when her
  turn ends, the cards built on her work are left as they are, and closing her window or a crash
  ends only the consultation (the sender is told it went unanswered);
- **a session ID** reaches that live session; a finished card's session, open or closed, reaches
  its card the same way.

A contact session's answer goes back to the window that wrote to it. Last Order can wait for a
finished Sister's answer with `misaka_sister_output` (`block: true`) before she goes on: it holds
until the consultation ends, and says how it ended.

A Sister who needs a decision she can't make herself asks Last Order this way, and her card waits
for the answer. Last Order brings the question to you when it is yours to decide.

## Cards and the board outside research

In ordinary chat, Last Order can split a request into cards for the Sisters. She lays the cards
out and waits for your go-ahead before starting work that costs money. Cards are Markdown files in
the project's `cards/` folder, each with its dependencies. `/board` or `misaka board` shows them;
`misaka task add TITLE --to SISTER --body-file FILE` adds one by hand, `misaka task start ID`
runs a ready one in the terminal, and `misaka task ID --delete` removes one with its history. Research runs use the same board and
cards.

A card whose contract names a file under `## deliverable` cannot be completed until that file exists
in `outputs/<card>/` in the project. The folder appears when the card writes to it, and it stays
when you delete the card. A card without a deliverable works in the project as it is.

In the panel, each card she starts opens in a pane beside her, in her tab. A finished card's pane
stays so you can read its last output, and Last Order closes it once she has the results. She
leaves alone panes still working a card (stopping one takes your confirmation), panes you opened,
and everything outside her own tab.

## Skills and sub-agents

A skill is a folder with a `SKILL.md`, in the [agentskills](https://agentskills.io) format.
Skills come from the project's `skills/` folder, then the role's, then the home's, then
`~/.agents/skills`; the first match wins. `misaka skills` lists, reviews, approves and installs
them, including an optional catalog that ships with MISAKA. `misaka bundles` saves a set of skills
under one name for a role.

Sisters can hand work to sub-agents. The built-in research types are `explorer` (finds things in
the indexed documents and on the web), `reader` (reads one section closely and quotes it
verbatim), `verifier` (checks quotations against the source text) and `general` (odd jobs, in the
Sister's own persona); `Explore` and `Plan` are for work on code. Add your own types in
`subagents/`: in the home, in a role's folder, or in a trusted project's `.misaka/subagents/`.
`/agents` in a Sister's window lists the types and the running sub-agents, and creates, edits or
deletes types. Last Order coordinates, so she has no sub-agents of her own.

## Allies

Allies are other vendors' coding agents, Claude Code and Codex, taking cards from the board the
way the Sisters do. Last Order gives an ally cards (with your go-ahead), messages it, stops it and
reads its results as she would a Sister's. In a research run an ally can take research, red-team
and divergence-review cards; a card's reviewer is always a Sister.

An ally runs in a pane of the panel, connected through the
[Agent Client Protocol](https://agentclientprotocol.com). The pane shows its turns as they happen.
Type a line there to send it to the ally; Ctrl-C cancels the turn that is running, and the card
carries on. The ally works with its card's tools as a Sister does, so its deliverables, findings
and conversation are recorded the same way. It reads messages between turns: mail to a busy ally,
and a line typed in its pane, go in as its next turn. Its usage counts against the vendor's quota,
outside MISAKA's token budget.

Enable allies in `settings.json`:

```json
"allies": {"claude": {}, "codex": {}}
```

`claude` and `codex` run through `npx` (install Node.js) and use the login this machine already
has. Codex runs with full access: no approval prompts, network on. Any other agent that speaks
the Agent Client Protocol can be added with its own command:

```json
"allies": {"opencode": {"command": ["opencode", "acp"], "description": "What it is good at."}}
```

`misaka allies` lists the enabled allies and whether each one can start, without spending any
quota. An ally is reached by its running card; it has no contact session.
