# The Living Specification

A document pattern for advancing one technical design across many separate,
stateless AI chat sessions. The document — not the conversation — holds the whole
state of the work. Each session loads it, makes one move, and writes it back.

The problem it solves: a design too large for one sitting returns across many
conversations, possibly with different models, and each one starts with no memory
of the last. Kept "in the chat," the design is gone when the chat ends. Kept in a
document built for an amnesiac editor — one canonical place per value, explicit
status on every fact, a decision log that keeps the rejected alternatives, a scope
fence, a few lines at the top that say where things stand — it survives, and gets
better.

## What's here

- **`live-spec.html`** — the methodology itself: the cornerstones and their
  principles, the session protocol, the seed a new spec is copied from, and its
  own decision log. It is also its own example: a live-system spec applying the
  pattern to itself, with its git history as the external record. Open it in a
  browser or read the HTML; it is one file and degrades to plain markup offline.
- **`parallel.html`** records how agents announce work, own repairs, and review
  the result that enters the target branch. Project instances carry the operating
  rules in `lspec.py`. Use `lspec announce --help` before concurrent edits and
  `lspec board rules` for the complete workflow. An outstanding shared repair
  has one owner, including when two clones begin the same review independently.
  Repair claims default to the project remote. Fork-only writers can enroll
  their writable forks in the project’s `.lspec/repair-remotes` file.
- **`hooks/pre-receive`** is an optional landing check for a self-hosted Git
  server. A hosted project can require `lspec verify-integration` on the current
  merge candidate through its existing checks or merge queue.
- **`background.html`** — how the pattern maps across hardware, software, process,
  agentic and project work; the anti-patterns; why HTML. Read it when adapting the
  pattern to a new domain.
- **`lspec.py`**, **`lspec_core/`** and **`hooks/`** — maintenance automation (Python standard
  library only, except `find`): a validator, a commit gate that asks each commit
  the questions the protocol says to ask, git hooks that hold it to its answers
  (sharing `hooks/lspec-hook-cache.py`, which verifies the installed helper
  against the selected Git blob, fetches a blob-keyed copy only on a miss and
  caches verified staged or committed package sources with checked-hash
  bytecode under `.git/lspec-pkg-v2-*`; old two-blob caches are read unchanged),
  the verbs that move content between repositories (`import`, `export`,
  `graduate`, `copy`), and `find`, which matches a question main gives no
  direction for against the supporting specs' passages and points a session to
  a file, and `pick`, which prints the route main splits that file along before
  the session reads it whole. The spec reads and
  operates without it. `python3 lspec.py --help` and `python3 lspec.py VERB
  --help` are its reference.
- **`util/`** — the carried utilities: `required.json` declares the complete
  file set and Python libraries; `seed.py` installs that set into a new
  repository in one command; `shape.py` prints the collection tree, sections,
  claims and dependency edges that `lspec serve` draws in its browser map.
- **`models/`** — the embedding model `find` runs: IBM's
  granite-embedding-small-english-r2, quantized to int8 and run in numpy by
  `lspec.py`. Apache-2.0, not MIT; its folder records the source revision, the
  changes made and how to rebuild it. It travels with `lspec.py`, which pins its
  checksums.
- **`lspec.css`** — the one classless stylesheet each spec loads; it is carried
  beside the tool, served offline by `lspec serve`, and travels with a copy or a
  graduation.
- **`serve.html`** — supporting spec for `lspec serve`, the collection read in a
  browser with a map and search; its design and decisions.
- **`serve.sh`** and **`serve.bat`** — double-click to read the collection in
  your browser: they run `python3 lspec.py serve --open`, a local server with a
  map and search beside every page (`lspec serve --help`). Reading only; the
  files are never changed.
- **`portability.html`** — how content moves between repositories: import, export,
  graduation, copying a main. Read it whole when a move does any of those.

The evaluation harness (scripted sessions that instantiate and operate specs
under the tool, scored against a pre-registered rubric) lives in its own
repository, [`live-spec-bench`](https://github.com/claybford/live-spec-bench), with its own living specification; it takes a
checkout of this repository as the artifact under test.

## Using it

Hand this repository to an AI coding agent — a clone, or at least its HTML
files, `lspec.py`, `lspec_core/`, `lspec.css`, `hooks/`, `models/`, `util/`,
`serve.sh`, `serve.bat` and `.gitattributes` — along with the work you want
captured, and say "capture this into this format." The agent instantiates a
living specification: a persistent, cross-session, human- and machine-readable
definition that any future session, or you, can pick up cold. The spec's
instructions are for the agent; yours is that one sentence.

To look before you leap: open `live-spec.html`, then `python3 lspec.py check`.

For a fresh repository, one command copies the complete set (utilities
included), initializes git, installs the four gate hooks and creates a `.venv`
with the declared libraries; add `--skip-libs` to defer that last step:

    python3 util/seed.py /path/to/new-repo spec.html

Then copy the seed into `spec.html`, resolve its slots and make the gated
`seed:` commit. `copy` and `graduate` also carry the set and install the hooks.
For the browser map without starting a server, run `python3 util/shape.py`.

`find` needs numpy; nothing else does, the git hooks included. The preferred
setup is a virtual environment managed by [uv](https://docs.astral.sh/uv/):

    uv venv && uv pip install numpy

With a `.venv` in the repository, `python3 lspec.py find` uses it on its own.
`start` and the post-commit hook keep its passage index in `.git/lspec/`
current, so a search answers without embedding the collection first.

## Reciprocal mirrors

Two collections that need each other's whole main can pair mirrored tracking
imports. Each side names the folder used by the other. For example, in A use
`--as middle --reciprocal left` and in B use `--as left --reciprocal middle`.
See [the pairing procedure](portability.html#reciprocal) and
`python3 lspec.py import --help`. Use `lspec serve` to follow return links
in a browser. To return to one-way tracking, retire the reverse import
upstream, then run `python3 lspec.py import --update middle --unpair` in A.

## Working on this repo

An agent session starts with `AGENTS.md`. Commit types come from the spec's
`data-commit-types`; never `seed:` here. Tests: `python3 tests/run.py --tier fast`
before a commit, `--tier all` before a push (`python3 tests/run.py --help`); run
them with numpy installed, or the `find` tests skip.

MIT. Clayton Ford, 2026.
