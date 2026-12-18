# Research Feeds

Combine public RSS, Atom, research publication metadata, and GitHub discovery in one local feed. The collector keeps a SQLite cache and exposes the same records through a CLI and JSON API.

The program runs on Linux with Python 3.10 or newer. GitHub discovery requires the GitHub CLI with an authenticated session. Ordinary feeds and public metadata can run by themselves if the GitHub search sources are removed from the catalog.

## Start the feed

```sh
install -d -m 700 "$HOME/.config/research-feeds"
install -d -m 755 "$HOME/.local/bin"
install -m 755 research-feeds.py "$HOME/.local/bin/research-feeds"
install -m 600 sources.example.json "$HOME/.config/research-feeds/sources.json"
"$HOME/.local/bin/research-feeds" refresh
"$HOME/.local/bin/research-feeds" serve
```

The server listens on `127.0.0.1:8396`. Add its combined RSS URL to a reader running on the same host.

| Address | Response |
| --- | --- |
| `/feed.xml` | Combined RSS 2.0 |
| `/v1/items` | JSON entries |
| `/v1/sources` | Fetch status and source counts |
| `/subscriptions.opml` | The direct RSS and Atom subscriptions |
| `/health` | Cache readiness and source health |

The RSS and item endpoints accept `q`, `topic`, `evidence`, `source`, and `limit`.

```sh
research-feeds latest --topic 'Experimental AI' --limit 10
research-feeds latest --source goose
research-feeds latest --query compiler
research-feeds sources
research-feeds refresh --source goose
research-feeds opml
```

## Refresh automatically

Copy the three units from `systemd/` into the user systemd directory. Enable `research-feeds-api.service` and `research-feeds-refresh.timer`. The timer checks each hour, and the source catalog determines when each source is due.

```sh
install -d -m 755 "$HOME/.config/systemd/user"
install -m 644 systemd/research-feeds-* "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now research-feeds-api.service research-feeds-refresh.timer
```

## Editorial labels

Release entries, project discoveries, preprint feeds, lab announcements, and publication records carry separate evidence labels. A repository discovery results from a search. Review the code and published evidence before recommending a result. A paper's conference or journal record can establish review status independently of where a copy was posted.

## Tests

```sh
python3 -B -m unittest discover -s tests
```
