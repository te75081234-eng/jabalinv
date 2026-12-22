# Jabal Thamir - Invoice & Quotation Maker

Single-page invoice and quotation generator (index.html) with two ways to run:

1. **Website (GitHub Pages)** - open from any phone/computer. Data is stored in that
   browser and can be synced to your Google Drive so every device sees the same invoices.
2. **Own server (optional)** - `python3 server.py` gives a SQLite database
   (see "Server mode" below).

## Invoices and quotations
One program, two document types: "+ New Invoice" and "+ New Quotation". Both are saved in the same
place (browser / Google Drive file `jabal-invoices-data.json`), listed in "Saved invoices" (filter: All / Invoices /
Quotations) and numbered separately (INV-n, Quote-n). A saved quotation can be turned into an invoice with
"Convert to Invoice". Print / PDF saves the document first. Quotation settings (title, prefix, first number,
phone, greeting, closing note) are in Settings. Invoices saved by the earlier version load unchanged.
In server mode (server.py) quotations are stored like invoices (recognised by the Quote- prefix).

## Login (website mode)
The website asks you to sign in with Google before showing any invoices. Your data is loaded from
your own Google Drive after sign-in, and "Sign out" saves to Drive and then removes the data from
that device. Different Google accounts never see each other's invoices (each has its own Drive file),
so for a shared team all staff must use the same Google account.
To avoid typing the Client ID on every new device, paste it into index.html:
    window.GOOGLE_CLIENT_ID = 'xxxx.apps.googleusercontent.com';
Note: this is a sign-in to YOUR Drive, not a password lock on the page itself - anyone can open the
page, but without your Google account they see no invoices. Server mode (server.py) has no login.

## Settings
The "Settings" button edits the company name, address lines, phone, email, document title,
currency, invoice-number prefix, default unit / tax % / notes and the signature caption.
Settings are saved with your data (browser, Google Drive, or the server database).

## Put it on GitHub Pages
1. Create a repository on GitHub (Pages on a free account needs a *public* repo).
2. Upload everything in this folder (index.html, server.py, README.md, .gitignore, .nojekyll).
3. Repo -> Settings -> Pages -> Source: "Deploy from a branch" -> Branch: main, folder: / (root) -> Save.
4. After a minute the site is live at https://YOUR-USERNAME.github.io/REPO-NAME/

Never upload `invoices.db` or `drive_config.json` (the .gitignore already blocks them).
The page itself contains only the company header, no customer data; invoices live in
your browser / your Google Drive.

## Google Drive sync (website mode)
One-time, about 5 minutes:
1. console.cloud.google.com -> create a project -> APIs & Services -> enable "Google Drive API".
2. OAuth consent screen -> External -> add your Gmail under "Test users".
3. Credentials -> Create credentials -> OAuth client ID -> type **Web application**.
   Under "Authorized JavaScript origins" add `https://YOUR-USERNAME.github.io`
   (no path, no trailing slash). Copy the Client ID.
4. Open the website -> tap "Drive sync" -> paste the Client ID -> tap "Drive sync" again
   and sign in with Google.

After that, every Save also syncs to a file named `jabal-invoices-data.json` in your Drive.
On a new phone/computer: open the site, paste the same Client ID, tap Drive sync - your
invoices appear. Changes from several devices are merged (newest edit wins).
The app can only see the file it created (scope drive.file).
Sync happens when you tap Save or Drive sync (Google asks for a fresh sign-in token about hourly).

## Server mode (optional)
    python3 server.py        ->  http://localhost:8000
Stores everything in invoices.db (SQLite). Automatic Drive backup for the server:
    python3 server.py drive-setup     (one time; needs an OAuth client of type "TVs and Limited Input devices")
    python3 server.py drive-restore   (on a new computer, with the server stopped)
Env: PORT, HOST (0.0.0.0 to share on your Wi-Fi - there is no login), INVOICE_DB.
