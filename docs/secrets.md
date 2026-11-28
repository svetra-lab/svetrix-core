# Secrets handling

This repository is private, but it is treated as if it could be shared. No secret is ever committed, not even encrypted, unless the owner decides otherwise later.

## What secrets will exist
Only read-only or message-only credentials: the Upstox Analytics Token (read-only, about one year) and the Telegram bot token. There is no execution credential anywhere in Svetrix (D-016, D-021).

## Where they live
- On the owner's Mac and later the VPS, outside any repository, for example `~/.config/svetrix/`.
- Encrypted at rest with [sops](https://github.com/getsops/sops) and [age](https://github.com/FiloSottile/age), or held in a password manager and injected at run time. The owner generates and keeps the age private key. It never enters a repository or an agent's environment.
- Read by the program from environment variables or a path given at start-up. The code never prints them and never writes them to the ledger or logs.

## Guards in this repository
- `.gitignore` excludes `.env*`, key files and data files.
- `scripts/check-staged.sh`, run by the pre-commit hook, runs gitleaks on staged changes and blocks data files and files over 512 KiB.
- The research agent holds no credential for this repository.

## If a secret is committed by mistake
Revoke and rotate it first, because a pushed secret is out of your control. Then remove it from history only if the owner asks.
