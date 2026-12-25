# Benchmarks

All numbers below are real, reproducible **offline** measurements run from a clean checkout against temporary vaults and outside-vault `--state` directories. No live vault or external API is used.

## Environment

| Field | Value |
|---|---|
| Commit | `d9fd30c` |
| CPU | Apple M5 |
| OS | `macOS-27.3.1-arm64-arm-64bit-Mach-O` |
| Python | `3.15.3` (stdlib only, zero external packages) |
| Search engine | SQLite FTS5 + built-in EN/TR stemmer (no embedding model or external tokenizer) |
| Storage | Local SSD, warm OS file cache |

All timings include full Python subprocess startup (`python3 -B vesper.py ...`). Medians are computed over 5 runs where applicable.

---

## 1. Search, Context, and Sync Latency (`benchmarks/local.py`)

Synthetic Turkish/English Markdown corpus with frontmatter, project tags, and repeated paragraphs.

| Notes | Initial `sync --passages` | `search` (rare) | `search` (project filter) | `search` (common) | `context` | Unchanged `sync` |
|---:|---:|---:|---:|---:|---:|---:|
| 100 | 267.2 ms | 52.7 ms | 50.5 ms | 55.5 ms | 66.4 ms | 63.0 ms |
| 1,000 | 561.4 ms | 72.2 ms | 56.6 ms | 85.9 ms | 94.2 ms | 72.8 ms |
| 3,000 | 1,239.0 ms | 113.7 ms | 67.3 ms | 154.2 ms | 160.1 ms | 95.6 ms |

```sh
python3 -B benchmarks/local.py
```

---

## 2. Retrieval Accuracy & Out-of-Vault Abstention (`benchmarks/eval_accuracy.py`)

12 curated English and Turkish notes (including morphological variants such as `depodaki`/`depo`, `adresi`/`adres`, `18.500`/`18500`, and `veritabanı`/`veri tabanı`) evaluated with 12 positive queries and 6 out-of-vault queries.

| Metric | Result | Median Latency |
|---|---:|---:|
| Positive Top-1 retrieval accuracy | **12 / 12 (100.0%)** | 50.6 ms (`search`), 52.8 ms (`context --no-sync`) |
| Out-of-vault abstention rate (0 records returned) | **6 / 6 (100.0%)** | 51.1 ms (`search`) |

```sh
python3 -B benchmarks/eval_accuracy.py
```

---

## 3. Mobile Inbox Offline Ingestion (`benchmarks/mobile_inbox_bench.py`)

Offline simulation writing UTF-8 `.json` capture files (mixed Turkish dictation/text payloads) into a local temporary directory.

| Existing Inbox Size | Disabled `run` | Empty `run` | Full Batch Import | Unchanged `run` | Incremental (+10 new notes) |
|---:|---:|---:|---:|---:|---:|
| 1,000 | 70.1 ms | 70.8 ms | 4,058.5 ms | 73.5 ms | 466.1 ms |
| 3,000 | 70.5 ms | 70.8 ms | 13,337.3 ms | 78.5 ms | 1,331.0 ms |

```sh
python3 -B benchmarks/mobile_inbox_bench.py
```

---

## Scope & Limitations

- These are **synthetic local benchmarks** measuring Vesper's actual CLI behavior on a single Apple M5 machine.
- The 12/12 accuracy and 6/6 abstention scores come from a small curated EN/TR fixture set; they demonstrate morphological matching and exact abstention behavior, not general semantic recall over arbitrary prose.
- Real iCloud Drive sync latency, background `launchd` wake timing, and Windows/Linux disk timings will differ.
