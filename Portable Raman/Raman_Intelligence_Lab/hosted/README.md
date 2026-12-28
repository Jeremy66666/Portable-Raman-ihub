# Raman Intelligence Lab web viewer

The viewer serves a read-only snapshot of the V2.2 measurements and saved model outputs. The login page contains a centered form. The [Windows application](../README.md) handles live local analysis and candidate fitting. The viewer has no connection to the instrument or workstation.

## Build and test

Use Node.js 22 or newer. No npm packages are required. From this directory run the following commands.

```sh
node scripts/build.mjs
node scripts/validate-artifact.mjs
node scripts/test-access.mjs
```

The build uses the example project ID for local checks when no hosting manifest exists. The access tests use disposable credentials and an in-memory bucket. They check denied requests, successful sign-in, expiry, logout and invalidation after a password change.

## Configure a separate installation

1. Copy `.openai/hosting.example.json` to `.openai/hosting.json` and fill in your own project ID. Bind a private R2 bucket as `BUCKET`. Do not enable public bucket access.
2. Configure `LAB_VIEWER_USERNAME`, `LAB_VIEWER_VERIFIER` and `LAB_SIGNING_KEY` through your host's secret settings. The portable source reads the username from the environment. Use the lowercase SHA-256 hex digest of a high-entropy, randomly generated UTF-8 viewer password for the verifier and an independent random signing key of at least 48 characters. Keep both secrets and all real account details out of source control.
3. With the matching local training records installed, run `scripts/export_ril_data.py` and `scripts/export_ril_records.py` using the workstation ML interpreter. The latter requires a private `ihub_reference.json` and its matching six saved jobs in the parent lab directory. Both scripts validate the snapshot before publication. They only write local files under the ignored `private-export/` directory.
4. Copy the verified `data/` and `records/` directories to the private bucket under `lab/v1/`. Rebuild with the real manifest and deploy the server artifact. Only the server should read those objects. Check that anonymous requests for `/data/catalog.json` and `/records/history.json` return HTTP 401 before sharing the site.

The repository excludes the live hosting manifest, credentials, scans, weights, reference reports and generated bundles. A fresh clone can run the access tests without those private files.
