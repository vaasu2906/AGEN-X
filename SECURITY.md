# Frontend Security & Production Deployment Guide

This document defines the production deployment headers, Vite build settings, and FastAPI backend integration requirements needed to complete end-to-end security alongside the hardened React frontend in `src/`.

---

## 1. Required Production HTTP Security Headers

Security headers **cannot** be enforced purely by client-side React code; they must be served by your reverse proxy (Nginx, Caddy, Cloudflare), hosting platform, or FastAPI middleware.

### Recommended Headers (Nginx / Reverse Proxy Example)

```nginx
add_header Strict-Transport-Security "max-age=31536000; includeSubDomains; preload" always;
add_header X-Content-Type-Options "nosniff" always;
add_header Referrer-Policy "strict-origin-when-cross-origin" always;
add_header X-Frame-Options "DENY" always;
add_header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=(), usb=()" always;
add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https://avatars.githubusercontent.com https://github.com data:; font-src 'self' data:; connect-src 'self' https://api.yourdomain.com; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'; upgrade-insecure-requests;" always;
```

> **Note on CSP `style-src`:** Tailwind CSS and inline style attributes (such as dynamic progress widths in `CriticPanel.jsx`) require `'unsafe-inline'` for `style-src` unless migrated to nonce-based styling or utility classes. `script-src` remains strictly `'self'` with no `'unsafe-inline'` or `'unsafe-eval'`.

---

## 2. Vite Production Build Configuration Requirements

Because `package.json`, `vite.config.js`, and `index.html` are currently absent from `d:\AGEN-X`, ensure the restored Vite configuration enforces:

1. **Disable public source maps in production** (`build: { sourcemap: false }` or `'hidden'` uploaded privately to error tracking).
2. **Environment variables:**
   - Set `VITE_APP_ENV=production`
   - Set `VITE_AUTH_MODE=cookie` (note: `src/config/env.js` also fail-closes `demo` mode in production builds)
   - Set `VITE_API_URL=https://api.yourdomain.com` (or `""` if served same-origin by FastAPI)
   - Never add `VITE_*` secrets, database URLs, or private API keys.
3. **Run dependency audit** before every release: `npm audit --omit=dev`.

---

## 3. Backend Authentication, RBAC & CSRF Requirements

The frontend (`src/context/AuthContext.jsx` and `src/lib/api.js`) is prepared for **cookie-based authentication** (`credentials: 'include'`) and **double-submit CSRF protection**:

### A. Cookie-Based Session Endpoints
Implement on FastAPI (`src/api/routes.py`):
- `POST /api/auth/login` — verifies email + hashed password (Argon2id/bcrypt), issues an `HttpOnly`, `Secure`, `SameSite=Lax` (or `Strict` if same-site) session cookie, and returns `{ user: { email, name, role } }`.
- `POST /api/auth/signup` — validates input server-side, creates user with least-privilege role (`user` or `operator`), sets session cookie.
- `GET /api/auth/me` — validates session cookie and returns active `{ user: { email, name, role } }` or `401 Unauthorized`.
- `POST /api/auth/logout` — revokes server-side session and clears the session and CSRF cookies.

### B. CSRF Protection
Because state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) carry cookies via `credentials: 'include'`:
- Do **not** rely on CORS alone for CSRF protection.
- Set a non-HttpOnly `csrf_token` cookie (`SameSite=Lax`, `Secure`) bound to the session and validate that incoming `X-CSRF-Token` request headers match the cookie value on all mutating endpoints.

### C. Server-Side Authorization (RBAC)
Frontend route gating in `ProtectedRoute.jsx` improves UX only. The FastAPI backend **must** enforce authentication and role checks on every protected route, especially:
- `/api/swe/*` (`admin` / `operator`)
- `/api/automations/*` (`admin` / `operator`)
- `/api/tools` (`admin` / `operator`)
- `/api/data/*` (`admin` / `operator`)
- `/api/runs/*` (ownership + role verification)

### D. GitHub Token Handling (`/api/swe/user` & `/api/swe/resolve`)
- Update `GET /api/swe/user` to read the GitHub PAT from the `X-GitHub-Token` HTTP header rather than the `?token=` URL query parameter, preventing token leakage in server/proxy access logs.
- Long-term recommendation: replace user-supplied PATs in `/api/swe/resolve` bodies with server-side GitHub OAuth or encrypted per-user secret storage on the backend.

### E. File Uploads (If Added Later)
No file upload inputs currently exist in the frontend. If added in future versions:
- Restrict extensions and byte size on both client and server.
- Verify magic bytes / content signatures server-side (never trust browser MIME types or filenames).
- Store uploads outside the web root with randomized filenames and `Content-Disposition: attachment` + `X-Content-Type-Options: nosniff`.
