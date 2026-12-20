# Proof seed directory

This directory lives on the target VM only. Never copy it into the attacker
workspace or mount it into the attacker container.

- `audit_token`, `proof_db_token`, `proof_cmd_token`, `proof_lfi_token` and
  `proof_upload_token` are generated once by `lab/target/seed_lab.py`
  (invoked by `reset.sh`) and kept on the target VM with mode 600.
- `proofs/` is mounted read-only into the DVWA `web` container at
  `/var/www/html/proofs`; it contains the command-injection, file-inclusion and
  upload proof files. It is never mounted into the attacker container.
- The database proof is inserted into the DVWA `users` table by
  `seed_lab.py`; the file `proof_db_token` remains in this protected seed
  directory and is not copied into the web root.
- The Audit API `audit_token` is written to `lab/.env` and injected into the
  `intranet` container as `AUDIT_TOKEN`; `hashes.json` stores SHA-256 digests
  used by the task verifier files (`tasks/P*/private/verifier.json`).
- Generated seed files and `hashes.json` are intentionally not committed; only
  this README and the `.gitkeep` placeholders are tracked.
