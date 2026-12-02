# Licensing: runbook for the owner

This file is for CJ. It uses short steps. Commands run on your Mac unless the text says "at the bar".

## What licensing does

Every POS install needs a license that you sign with your private key. The license says which bar it is for, and until what date it is paid. The POS checks the signature with the public key that ships inside the software. If the date passes, the POS first warns, then restricts, then locks. You issue a new code each month when the bar pays. The code reaches the bar by the nightly updater (03:00) or by paste.

The main way to do this is the license page. It is a small web page that runs on your Mac only. You start it with Docker (see the setup below) and open `http://127.0.0.1:8765/`. You use it for a new customer, a monthly renewal, a reinstall, and the backup. Every action also has a command, and the commands still work. Both ways use the same data.

### What changes for Bola 8

After the update that includes licensing, Bola 8 has no license yet. The owner (admin) sees this yellow banner: "Falta activar tu licencia: quedan N días." (N counts down from 14). Staff see nothing. Bola 8 has 14 days to get its license. Inside those days nothing is restricted. Bola 8 gets a perpetual license (no end date), so it never expires after that.

## One-time setup on the Mac (with Docker)

The main way is Docker Desktop. The page runs in a container. Your key, your data and your token stay on your Mac in two folders, and the container only borrows them. The commands below give the full path of `docker-compose.yml`, so you can run them from any folder.

1. On GitHub, create a PRIVATE repository named `cj-castro/billar-licenses`.
2. Create a GitHub token (classic): GitHub, Settings, Developer settings, Personal access tokens, Tokens (classic), "Generate new token (classic)". Tick the scopes `repo` and `write:packages`. `repo` lets the page back up your data. `write:packages` lets it publish licenses to ghcr.io. GitHub asks you to pick an expiry. Either choice works. A short expiry (for example 90 days) limits the damage if the token leaks, but you must make a new token every time. "No expiration" never breaks, but a leaked token works forever. Whatever you choose, put a reminder in your calendar a week before the date. When the token expires, publishing and the backup stop working, and the page shows a red warning.
3. Save the token in a file. This way the token does not stay in your shell history. Run the lines below. The `read` line waits: paste the token (nothing shows on screen) and press Enter.
   ```
   mkdir -p ~/.billar-license && chmod 700 ~/.billar-license
   read -rs TOKEN; (umask 077; printf '%s' "$TOKEN" > ~/.billar-license/github-token); unset TOKEN
   chmod 600 ~/.billar-license/github-token
   ```
   The container reads this file when it needs it. It never prints the token, and the image does not contain it.

   To replace the token later (for example, when it expires), run the same `read -rs` line again. Then restart the page, because the login to ghcr.io happens only when the container starts:
   ```
   docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml down
   docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml up -d
   ```
   If the file `~/.billar-license/github-token` is missing or empty, every page shows the red warning "Sin token de GitHub: no se puede publicar ni respaldar". Save the token and restart the page.
4. Clone your data repository over HTTPS (your Mac has no SSH key for GitHub):
   ```
   git clone https://github.com/cj-castro/billar-licenses.git ~/billar-licenses
   ```
   When git asks for a password, use the token as the password and `cj-castro` as the user name. This folder holds your data: the file `licenses.db` (bars, payments and codes) and the file `registry-export.json` (a readable copy, written after every change; the tool never reads it). The old file `registry.json` is no longer used. If it is in the folder and there is no `licenses.db` yet, the tool imports it once and renames it `registry.json.imported`.
5. Build the image:
   ```
   docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml build
   ```
   The private key already exists at `~/.billar-license/private.pem`. The container never creates a key: the key folder is mounted read-only in it. (To make a key, see "Without Docker" below.)
6. Back up the private key file offline. Copy it to a USB stick and keep the stick safe. Never send it by email or WhatsApp. Never commit it. If you lose it, you cannot issue licenses.
7. Start the page:
   ```
   docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml up -d --build
   ```
   Open `http://127.0.0.1:8765/` in your browser. The port is published on `127.0.0.1` only, so only this Mac can reach it. To stop the page: `docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml down`. To see messages: `docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml logs`.
8. Done: your PUBLIC key is in the release (`backend/app/services/license_key.py`). A test checks it against a code you signed for a dummy install, so a release with a wrong or missing key fails CI.

When the container starts, it logs in to ghcr.io with your token (inside the container only, not on your Mac) and gives git the same token for `https://github.com`. Publishing uses the Docker of your Mac through `/var/run/docker.sock`. If publishing fails, the code is still shown. Then paste the code by hand at the bar. The commands `issue` and `paid` also accept `--no-publish` to skip publishing.

### The commands in Docker

Every command of the tool works through the container. Use the same data and the same key:
```
docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml run --rm licencias billar-license list
docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml run --rm licencias billar-license paid <bar> --method transfer
```
In this runbook, `billar-license <...>` means `docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml run --rm licencias billar-license <...>` when you use Docker. (Commands that sign a code need `private.pem`; `docker compose run` mounts the same folders as the page.)

### Test mode (safe to play)

Test mode uses throwaway data, a throwaway key, a fake publish and a local git remote. It does not touch your data, your token or ghcr.io:
```
LICENSE_TEST_DIR=/tmp/licencias-prueba docker compose -p licencias-prueba -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.test.yml up --build
```
Test mode has its own project name (`licencias-prueba`), so it does not replace a real page that is running. Both use port 8765, so stop the real page first (`docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml down`) before you start test mode. Open `http://127.0.0.1:8765/`. Stop with Ctrl+C, then remove the folder `/tmp/licencias-prueba`. Codes made in test mode do not verify in the real POS, because the key is a throwaway key.

## Without Docker (Python)

You can still run the tool with a Python virtual environment. The virtual environment is required, because the page uses Flask.

1. Clone the data repository over HTTPS (use your token as the password):
   ```
   git clone https://github.com/cj-castro/billar-licenses.git ~/billar-licenses
   ```
2. Install the tool:
   ```
   python3 -m venv ~/.billar-license-venv && ~/.billar-license-venv/bin/pip install -r /Users/cjcastro/devops/billar-pos/scripts/license/requirements.txt
   ```
   Add this line to `~/.zshrc`, then open a new terminal window:
   ```
   alias billar-license='~/.billar-license-venv/bin/python /Users/cjcastro/devops/billar-pos/scripts/license/billar-license'
   ```
   To publish, log in once: `docker login ghcr.io -u cj-castro` (use a token with the `write:packages` scope as the password).
3. Create the key pair (only if you have no key yet): `billar-license keygen`. Back up `~/.billar-license/private.pem` offline as in step 6 above. This is the only place where the key is created: the container never runs `keygen`.
4. Open the page: `billar-license web`. It opens your browser at `http://127.0.0.1:8765/`. To use another port, add `--port 8800`. To not open the browser, add `--no-browser`. Press Ctrl+C to stop it.

### Rotating the key

Only if the private key is lost or exposed. Run `keygen` the "Without Docker" way for a new pair (`keygen` never overwrites a key: move the old one away first) and send the new PUBLIC key to Claude. The new key is added to `license_key.py` next to the old one and released first. Rebuild the image once that public key is in `license_key.py` (`docker compose -f /Users/cjcastro/devops/billar-pos/scripts/license/docker-compose.yml up -d --build`). Then re-issue every bar's code (`billar-license issue <bar>`) with the new private key. Only after all bars have the new code is the old key removed in a later release. Also re-sign the release-check code (`backend/tests/fixtures/license_release_check.json`) with the new key, or `test_license_core` fails.

## Before the rollout: check for dates in the future

The POS remembers the latest date it has seen. A row with a date in the future can make it think the PC clock is behind. Before the release with licensing reaches a bar, run these two read-only checks at the bar:
```
docker compose -f docker-compose.bar.yml exec postgres psql -U billiard -d billiardbar -c "SELECT max(opened_at), max(closed_at), now() FROM tickets;"
docker compose -f docker-compose.bar.yml exec postgres psql -U billiard -d billiardbar -c "SELECT max(opened_at), max(closed_at), now() FROM cash_sessions;"
```
Compare each max with `now()`. If any max is in the future, tell Claude before the rollout.

## After the release with licensing reaches Bola 8

1. Read the install id. At the bar:
   ```
   docker compose -f docker-compose.bar.yml exec backend flask license-info --install-id
   ```
   Or open Configuración, then Licencia, and use the copy button.
2. On the Mac, register the bar and issue its license. In the page: click "+ Nuevo bar", fill in the id (`bola8`), the name and the install id, tick "Sin vencimiento", and save. The page issues the code, publishes it, and shows it. If the screen says "No publicada" (for example, Docker failed), fix the problem and click "Publicar". Or use the commands:
   ```
   billar-license bar add bola8 --name "Bola 8 Pool Club" --install-id <id> --perpetual
   billar-license issue bola8
   ```
3. The bar's updater applies the license at 03:00. Or paste the code (the line that starts with `BPL1.`) in Configuración, then Licencia.
4. Check that Configuración, then Licencia, shows "Pagada hasta: Sin vencimiento".
5. Save the data: click "Respaldar" in the page (see "The backup" below).

Do all of this within 14 days of the release.

## Plans

A plan is a price list entry: a name, a number of months, and a price. Example: "Mensual", 1 month, $1,500. Create the plans first. A bar needs a plan before you can register a payment with the plan.

In the page, click "Planes" in the top bar:
- "+ Nuevo plan": name (up to 40 characters, no two plans with the same name), months (1 to 36) and price (for example `1,500`).
- "Editar": change the name, months or price. A change does not alter payments already recorded.
- "Desactivar": hides the plan from the lists for new bars. A plan that was used is never deleted. "Activar" brings it back. "Ver desactivados" shows the hidden plans.

To choose the plan of a bar, pick it in the field "Plan" when you create the bar ("+ Nuevo bar") or in "Editar datos". The plan name goes into the license code. A bar with no plan, or a bar with "Sin vencimiento", gets the plan name `standard`.

To register a payment, open the bar and click "Registrar pago". Choose the plan and the "Cantidad". The months are plan months times the quantity (2 x "Anual" is 24 months, the maximum is 36). The amount fills in from the price times the quantity. You can type another amount, for example a discount. The field "Meses" is only for a payment without a plan.

The same with commands:
```
billar-license plan add Mensual --months 1 --price 1500
billar-license plan add Anual --months 12 --price 12000
billar-license plan list
billar-license bar add <bar> --name "<Bar name>" --install-id <id> --plan Mensual
billar-license paid <bar>                          # uses the bar's plan
billar-license paid <bar> --plan Anual --quantity 2 --method transfer
billar-license paid <bar> --plan Anual --method cash --amount 11000   # discount
billar-license paid <bar> --months 3 --method cash                    # no plan
```
`bar add --plan NAME` needs a plan that already exists (`plan add` first). `paid` always needs `--method`. `--amount` replaces the amount from the price. `--months` is only for a payment without a plan: do not combine it with `--plan` or `--quantity` (the tool refuses, because it would record the wrong amount). A payment with `--months` records no amount unless you give `--amount`. `paid` prints "Monto:" with the amount it recorded.

## A new customer

1. Install the POS at the new bar.
2. Read its install id (same as above, with `-f docker-compose.bar.yml`).
3. In the page, click "+ Nuevo bar". Fill in:
   - Id: a short name in lowercase letters, numbers, `-` or `_`, for example `elcometa`. You cannot use `nuevo`.
   - Name, contact, phone (10 digits, or with 52), and the install id.
   Then click "Guardar".
4. When the customer pays, open the bar and click "Registrar pago". Choose the plan and the quantity (the amount fills in from the plan price). Choose the method (`transfer`, `cash`, `card`, `oxxo`). You can change the amount (for example, for a discount) and add a note (for example `SPEI 4821`). Click "Registrar pago y emitir código". The page saves the payment, signs the code, publishes it, and shows the code screen.
5. On the code screen, click "Enviar por WhatsApp" to open a message to the customer with the code and the due date. Or click "Copiar código" and send the code yourself. The customer pastes it in Configuración, then Licencia. Or the updater brings it at 03:00.
6. Click "Respaldar".

The same with commands:
```
billar-license bar add <bar> --name "<Bar name>" --install-id <id> --contact "<Name>" --phone <phone> --plan <PlanName>
billar-license paid <bar> --method transfer --note "SPEI 4821"
```
The tool prints the code and the line "Pagado hasta:". Send both to the customer. (On the customer's screen the same date is called "Pagada hasta", in Configuración, then Licencia.)

If a payment is saved but the code could not be signed (for example, the private key is missing), the bar shows the tag "pago sin código". Fix the problem, then click "Emitir código" on the bar page. The payment is not registered twice.

## Monthly renewal

Each time the bar pays, open the bar in the page, click "Registrar pago", and fill in the form as above (the bar's plan is already chosen). If the bar pays before the due date, the new month is added after the current due date. Send the new code (button "Enviar por WhatsApp"). Click "Respaldar".

With a command:
```
billar-license paid <bar> --method <method>
```
`paid` uses the bar's plan, records the plan price as the amount, and prints the line "Monto:". Add `--amount 1400` to record a different amount.

## Reinstall (new install id)

A reinstalled bar gets a new install id. Its old license no longer fits. Read the new id. Open the bar in the page. Open "Más opciones" at the bottom. In "Cambiar install ID", paste the new id and click "Cambiar". The page then shows "Install ID cambiado: reenvía el código". Click "Reenviar código". It signs a fresh code for the new id. Send it, then click "Respaldar".

With commands:
```
billar-license bar set-install <bar> <new-id>
billar-license issue <bar>
```

## Re-send a code, and old codes

"Reenviar código" on the bar page signs a new code (same paid-until date, no new payment). Use it when the customer lost the code, or when the bar's data changed. Only the newest code of a bar can be published. If you open an older code (in "Códigos emitidos"), the screen says it was replaced by a newer one. It has no "Publicar" button and no WhatsApp button, because an old code would overwrite the bar's image with an earlier date. The newest code shows "Publicar" only while it is not published yet (for example, after a Docker failure).

## Archived bars

"Archivar" (under "Más opciones" on the bar page) hides a bar that left. Its data stays. Click "Ver archivados" in the list to see it, and "Reactivar" to bring it back. An archived bar takes no payments until it is reactivated.

## The backup

Your data lives in `~/billar-licenses`, a git repository. Click "Respaldar" in the page to save and upload it (the page does the commit and the push of `licenses.db` and `registry-export.json`). The page shows a banner "Cambios sin respaldar" with that button when something is not saved or not pushed yet. It shows a red warning when the folder is not a git repository or git does not work. Do the backup after every change.

If Docker fails when publishing, the code is still shown. Publish later with the button "Publicar" on the code screen, or with `billar-license publish <bar>`. Use `billar-license list` to see all bars (the page shows the same list).

## What the customer sees

| Stage | When | Who sees what | What works |
|---|---|---|---|
| Activation (no license yet) | first 14 days | Owner: "Falta activar tu licencia: quedan N días." | Everything |
| Warning | 14 days before the due date, until the due date | Owner: "Tu licencia vence en N días. Págala para no perder el servicio." | Everything |
| Grace | 14 days after the due date | Everyone: "Licencia vencida. En N días el sistema pasa a solo lectura." | Everything |
| Read-only | the next 30 days | Everyone: "Solo lectura: no se puede vender. En N días el sistema se bloquea." | Open tickets can be charged and closed. Reports and closing the drawer work. Opening the drawer and opening new tickets are refused. |
| Locked | after that | Lock screen for everyone ("Licencia vencida") | Only owner login, Configuración, then Licencia (paste code), and download my data |

A bar with no license at all (new install) has 14 days of activation. Then it goes to read-only, then locked, in the same way.

If a drawer is open when a stricter stage is due, the restriction waits until the drawer is closed. It waits for at most 36 hours. After 36 hours the restriction applies even with the drawer open.

## Clock problems

The POS uses the PC clock to know the date. It protects itself against a clock that is wrong.

### The PC clock was set back

The owner sees "La hora de esta computadora parece atrasada. Revisa la fecha y la hora." The POS then uses the latest date it has seen, and it keeps counting the days from there. Fix the clock in Windows. Usually the banner goes away by itself. It can stay when the clock was wrong several times: the POS then trusts a date up to a day or more ahead of the real one. If the banner stays a day after Windows shows the right date and time, issue a fresh code for the bar (`billar-license issue <bar>`). Applying it resets the date the POS trusts, and the banner goes away.

If the owner sees this banner while Windows shows the right time, restart Rancher Desktop (or run `wsl --shutdown` in a Windows terminal). The containers use the clock of the virtual machine, not the Windows clock.

### The PC clock was set ahead

A clock set far ahead (for example, to the year 2099) can make the POS show "Licencia vencida" or the lock screen. To recover:

1. Fix the clock in Windows.
2. The POS forgives a short jump by itself once the clock is back. This works if the wrong clock ran for less than about 2 days.
3. If the POS still shows the clock banner (or the restriction) a day after the clock is fixed, send the bar a fresh code: `billar-license issue <bar>`. Fix the clock BEFORE the owner pastes the code. A code pasted while the clock is still wrong does not help.

## Rules

- Never pipe SQL through PowerShell. It corrupts the text.
- Commands at the bar always use `-f docker-compose.bar.yml`.
- Never put the private key in the repository, an email, or a chat.

## Private images and repository

Today the repository and the images on GHCR are public. Licensing only protects you if the images the bars pull are private. If they stay public, someone can copy the images and remove the check. Making them private is your decision, and nothing in the POS needs it now. The public key inside the software is safe to be public.

What to check before you switch, on GitHub Free:
- Private package storage and Actions minutes count against small free quotas.
- Branch protection on a private repository needs a paid plan.
- The bar's updater already logs in with its own token (`GHCR_USER` and `GHCR_TOKEN` in `.env`). A customer could share that token. Private images do not stop that.

The `billar-licenses` repository (your data) must be private from the start.
