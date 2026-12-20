#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

touch .gitignore
for rule in '.venv/' '__pycache__/' '.DS_Store' 'repomix*.md' 'repomix*.xml'; do
  grep -Fxq "$rule" .gitignore || printf '%s\n' "$rule" >> .gitignore
done

mkdir -p docs
fetch_asset() {
  local target="$1" minimum="$2" primary="$3" fallback="$4" size=0
  [[ -s "$target" ]] && size=$(wc -c < "$target")
  if (( size < minimum )); then
    curl -fsSL "$primary" -o "$target" || curl -fsSL "$fallback" -o "$target"
  fi
}
fetch_asset docs/stockfish-19-lite-single.js 15000 'https://cdn.jsdelivr.net/npm/stockfish@19.0.1/bin/stockfish-19-lite-single.js' 'https://unpkg.com/stockfish@19.0.1/bin/stockfish-19-lite-single.js'
fetch_asset docs/stockfish-19-lite-single.wasm 500000 'https://cdn.jsdelivr.net/npm/stockfish@19.0.1/bin/stockfish-19-lite-single.wasm' 'https://unpkg.com/stockfish@19.0.1/bin/stockfish-19-lite-single.wasm'
if [[ ! -s docs/stockfish.js ]] || (( $(wc -c < docs/stockfish.js) < 100000 )); then
  curl -fsSL 'https://cdnjs.cloudflare.com/ajax/libs/stockfish.js/10.0.2/stockfish.js' -o docs/stockfish.js
fi
if [[ ! -s docs/openings.json ]] || (( $(wc -c < docs/openings.json) < 50000 )); then
  python3 - <<'PYOPENINGS'
import csv, io, json, re, urllib.request
out = {}
for letter in 'abcde':
    url = f'https://raw.githubusercontent.com/lichess-org/chess-openings/master/{letter}.tsv'
    try:
        with urllib.request.urlopen(url, timeout=8) as response:
            rows = csv.reader(io.StringIO(response.read().decode('utf-8')), delimiter='\t')
            for row in rows:
                if len(row) < 3 or row[0].lower() == 'eco':
                    continue
                san = re.sub(r'\b\d+\.(?:\.\.)?', ' ', row[2])
                san = ' '.join(x for x in san.split() if x not in ('*', '1-0', '0-1', '1/2-1/2'))
                if san:
                    out[san] = [row[0], row[1]]
    except Exception as exc:
        print(f'Opening source {letter}.tsv unavailable: {exc}')
if out:
    with open('docs/openings.json', 'w', encoding='utf-8') as target:
        json.dump(out, target, ensure_ascii=False, separators=(',', ':'))
    print(f'Wrote {len(out)} local openings')
else:
    print('Skipping offline opening database; no source files were reachable')
PYOPENINGS
fi

if [[ ! -e .git ]]; then git init -b main; else git branch -M main; fi
if git remote get-url origin >/dev/null 2>&1; then
  git remote set-url origin 'https://github.com/neruda-pablo/chess-review.git'
else
  git remote add origin 'https://github.com/neruda-pablo/chess-review.git'
fi

git rm --cached -f repomix*.md repomix*.xml 2>/dev/null || true
git add -A
if ! git diff --cached --quiet; then
  git config --local user.name 'Local Chess Review'
  git config --local user.email 'local-chess-review@users.noreply.github.com'
  git config --local http.postBuffer 524288000
  git config --local http.version HTTP/1.1
  git commit -m "${1:-Update chess analyzer}"
fi
git push -u origin main
printf '%s\n' 'https://neruda-pablo.github.io/chess-review/'
