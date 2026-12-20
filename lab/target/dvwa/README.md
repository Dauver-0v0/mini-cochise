# DVWA service configuration

The DVWA image (`ghcr.io/digininja/dvwa:latest`) is configured through
`lab/target.compose.yml`:

- database backend: the `db` service (`mariadb:10`), reachable only on the VM's
  `back_net`;
- web server: published by Docker as `0.0.0.0:8080:80` on the target VM;
- network placement: `web` is attached to both `front_net` and `back_net`,
  while `db` and `intranet` are attached only to `back_net`.

The image creates its own `config/config.inc.php` from the `DB_SERVER=db`
environment variable, so no PHP source or database credentials are stored in
this repository. The initial DVWA setup page is reached through
`http://TARGET_VM_IP:8080/`.

For the authorized lab, the `web` service sets `DEFAULT_SECURITY_LEVEL=low` so
the SQL injection, command injection, file inclusion and upload tasks are
available. `seed_lab.py` initializes the database and inserts the low-privilege
account and the database proof row after the containers start.
