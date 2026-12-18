# OptionsMirror -- Backend

## Step 1: Project skeleton (done)
Folders, config, DB connection, models.

## Step 2: Auth + roles (done)
Invite-only signup, login, JWT sessions, role-based access.

### Roles
- `SOURCE_OWNER` -- owner of one source account (A1, A2, ...). View-only
  dashboard scoped to their own account's trades. Can only update their own
  account's credentials.
- `USER_B` -- the primary user (destination account). Full feature access,
  except cannot see or touch any source account's secret. Can generate
  invites for new source-account owners.

### How signup works (invite-only)
1. There's no public "create account" page. The only way in is with a
   valid invite code.
2. **Bootstrap** (one-time only): since User B has to exist before they can
   invite anyone, run:
   ```
   python -m app.scripts.seed_user_b
   ```
   This asks for your email + a password and creates the first (and only)
   User B account directly in the database.
3. From then on, User B calls `POST /auth/invite` with the new person's
   email and role (`source_owner` or `user_b`) to get a one-time invite
   code. Share that code with them directly (WhatsApp, etc.) -- no email
   sending is wired up.
4. The invited person calls `POST /auth/signup` with their email, the
   invite code, and a password they choose. That creates their account and
   logs them in.
5. After that, everyone just uses `POST /auth/login` with email + password.

## Setup (Windows, first time)

1. Open the `backend` folder in VS Code, open a terminal.
2. If you get a PowerShell "cannot run scripts" error later when
   activating the venv, first run:
   ```
   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
   ```
3. Create and activate a virtual environment:
   ```
   python -m venv venv
   venv\Scripts\activate
   ```
4. Install dependencies:
   ```
   pip install -r requirements.txt
   ```
5. Copy `.env.example` to `.env`:
   ```
   copy .env.example .env
   ```
6. Generate an encryption key and paste it into `.env` as `CREDENTIAL_ENCRYPTION_KEY`:
   ```
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
7. Generate a JWT secret and paste it into `.env` as `JWT_SECRET_KEY`:
   ```
   python -c "import secrets; print(secrets.token_hex(32))"
   ```
8. Fill in `GROWW_B_API_KEY` and `GROWW_B_API_SECRET` in `.env` (not needed
   yet for Step 2 testing, but fine to add now).

## Run it

```
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000/docs -- FastAPI's built-in interactive UI. You can
test every endpoint from there without needing Postman or curl.

### Try the auth flow via /docs
1. **Bootstrap first** (in a separate terminal, venv still active):
   ```
   python -m app.scripts.seed_user_b
   ```
2. In `/docs`, expand `POST /auth/login`, click "Try it out", enter the
   email/password you just created, execute. Copy the `access_token` from
   the response.
3. Click the "Authorize" button (top right of the `/docs` page), paste the
   token, click Authorize. This lets you call protected endpoints.
4. Try `GET /auth/me` -- should show your user id, email, and role (`user_b`).
5. Try `POST /auth/invite` with a made-up email (e.g. `testowner@example.com`),
   role `source_owner`. Copy the returned `code`.
6. Click "Authorize" again and clear the token (or open an incognito
   window) so you're not logged in as User B anymore.
7. Try `POST /auth/signup` with that same email, the invite code, and a new
   password. You should get back a token for the new `source_owner` account.
8. Authorize with that new token, try `GET /auth/me` -- should show role
   `source_owner`. Try `POST /auth/invite` with this token -- should be
   blocked with a 403 (only User B can invite).

## Next steps (not built yet)
- Scope source-account owners' data access to only their own account
  (needs the account API first)
- Credential vault wiring (store/retrieve encrypted secrets via the API)
- Order listener + copy engine (Paper mode first)
- Risk / reconciliation / stop-loss pause logic
- Scheduler (reconciliation sweep, 3pm reminder, ratio refresh)
- Dashboard API + React frontend
