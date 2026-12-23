# Install, upgrade and roll back Grant

One installation runs natively on one Linux host. No container is used. Grant
listens on loopback only; your reverse proxy provides HTTPS.

## Before you start

| Need | Detail |
| --- | --- |
| Host | Linux with systemd, Python 3.12 or newer including `venv` (Debian/Ubuntu: `python3-venv`) |
| Package | `datarelay-grant-<head>.tar.gz` built for the same Python version and platform |
| Recorded values | The source commit and package SHA-256, received separately from the package |
| Address | A DNS name, a TLS certificate and a reverse proxy, for example nginx |
| Mail | An SMTP account that supports STARTTLS |

No internet access is needed: the package contains the web console and every
Python dependency, each fixed to an exact hash.

## Install

Unpack only the installer, then let it verify the whole package itself:

```sh
tar -xzf datarelay-grant-<head>.tar.gz datarelay-grant/deploy datarelay-grant/tools
sudo python3 datarelay-grant/deploy/grantctl.py install \
  --archive datarelay-grant-<head>.tar.gz --head <commit> --sha256 <sha256> \
  --origin https://grant.example.com
```

Keep `grantctl.py` somewhere permanent; later commands below shorten it to
`grantctl`. If the public address uses its own port, such as
`https://grant.example.com:8443`, the proxy already occupies that port, so add
`--listen-port 8794`.

The installer creates:

| Path | Content |
| --- | --- |
| `/opt/datarelay-grant/releases/<version>` | Code and Python environment of each version |
| `/opt/datarelay-grant/current` | The active version |
| `/var/lib/datarelay-grant` | Configuration, encryption key, database and backups; readable only by the service account |
| `/etc/systemd/system/datarelay-grant.service` | Service running as the `datarelay-grant` account without privileges |

Create the first administrator with the command the installer prints. It asks for
the password twice without showing it. There is no default account. Then:

```sh
sudo grantctl start
```

### Reverse proxy

nginx example. Pass the public host name unchanged:

```nginx
server {
    listen 443 ssl;
    server_name grant.example.com;
    ssl_certificate     /etc/ssl/grant.crt;
    ssl_certificate_key /etc/ssl/grant.key;
    client_max_body_size 1m;

    location / {
        proxy_pass http://127.0.0.1:8794;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
```

To let Grant limit administrators by network, also set
`"trust_proxy_client_address": true` as described in
[Operations](OPERATIONS.md#accounts-sessions-and-administrator-networks).

### Mail and callback addresses

Edit `/var/lib/datarelay-grant/grant.json` and restart. The file contains the
encryption key and the SMTP password, so keep its mode at 0600.

```json
{
  "smtp_host": "smtp.example.com",
  "smtp_port": 587,
  "smtp_user": "grant",
  "smtp_password": "...",
  "smtp_from": "grant@example.com",
  "callback_urls": ["https://receiver.example.com/grant-outcomes"]
}
```

Add these keys to the existing file. Outcomes are sent only to addresses listed
in `callback_urls`. Then follow the [administrator manual](ADMIN_GUIDE.md).

## Check

```sh
sudo grantctl status
```

`healthy: true` means the service answers and its database passed the full check.
Logs: `journalctl -u datarelay-grant`.

## Upgrade

```sh
sudo grantctl upgrade --archive <new package> --head <commit> --sha256 <sha256>
```

1. The package and the saved database are verified while Grant keeps running.
2. Grant stops, and a verified backup is written to `/var/lib/datarelay-grant/backups`.
3. The database is upgraded in one transaction, then the new version starts.
4. If it is not healthy within 40 seconds, the previous version returns by itself.

A failed upgrade that had changed the database restores the backup. Grant is then
**paused**: see *After a restore*. Expect a short interruption; approval links in
mail keep working afterwards.

## Roll back

```sh
sudo grantctl rollback
```

If the newer version changed the database format, the older version cannot read
it. The command then stops and asks for `--restore-backup`, because everything
recorded after the upgrade stays only in the file it sets aside
(`replaced-<time>.sqlite`). Nothing is deleted.

### After a restore

A restored database may not know about mail, callbacks or executions that already
happened. Grant therefore signs everyone out and sends or authorizes nothing until
you have compared it with the connected systems and confirmed:

```sh
cd /opt/datarelay-grant/current
sudo -u datarelay-grant .venv/bin/python -m grant.cli \
  --config /var/lib/datarelay-grant/grant.json \
  recovery-resume --acknowledge-external-reconciliation
```

This cancels open requests that were not executed and marks uncertain executions
as unknown. Ask requesters to submit cancelled requests again.

## Back up

Upgrades take their own backup. For regular backups, run this daily and copy the
result off the host:

```sh
cd /opt/datarelay-grant/current
sudo -u datarelay-grant .venv/bin/python -m grant.cli \
  --config /var/lib/datarelay-grant/grant.json \
  backup --output /var/lib/datarelay-grant/backups/daily-$(date -u +%Y%m%dT%H%M%SZ).sqlite
```

Store `grant.json` separately and securely. Without its `encryption_key` a backup
cannot decrypt integration secrets or MFA enrollments.

## Remove

```sh
sudo systemctl disable --now datarelay-grant
sudo rm /etc/systemd/system/datarelay-grant.service && sudo systemctl daemon-reload
sudo rm -r /opt/datarelay-grant
```

This keeps all data in `/var/lib/datarelay-grant`. Delete that directory and the
`datarelay-grant` account only when the approval records are no longer needed.

## Messages

Every refusal starts with `GRANTCTL_REFUSED:` and states what was kept.

| Message | Meaning |
| --- | --- |
| Package verification failed | The package does not match the recorded commit or hash. Nothing was changed. |
| no bundled dependencies | The package was built without `--wheels`. |
| The saved database did not pass verification | Damaged or foreign database. Grant keeps running; restore a good backup. |
| did not become healthy. Returned to … | The previous version is active again. Read the service log before retrying. |

## Build a package

On a machine with the same platform and Python version as the target, from a clean
commit with the private Foundation packages prepared:

```sh
python3 tools/build_candidate.py --wheels
```

The output shows the commit and SHA-256 to record. The package contains private
DataRelay components; do not publish it.
