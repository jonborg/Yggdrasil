# Yggdrasil

Yggdrasil is a private, offline family-tree manager for Windows. It runs on your
computer, opens in your web browser, and stores its database and attachments
locally.

## What it does

- Add and edit family members, their parents, children, and partners.
- Record each person's baptism date and place, plus multiple wedding dates and
  places shared by each pair of partners.
- Browse ancestor or descendant pedigree charts, including the selected
  person's siblings and partners, across up to 30 generations; switch to a
  generation list or search the family.
- Attach profile and identification card photos, and scanned or DOCX/PDF
  records (such as birth, baptism, and marriage certificates) to a person.
- Import a GEDCOM export from Geni or MyHeritage, including birth, baptism,
  death-place, and wedding details. Review possible matches before confirming.
- Create and restore a backup containing the family database and attachments.

The app does not connect to Geni, MyHeritage, or a cloud service. Export a
GEDCOM file from the genealogy service and import that file into Yggdrasil.

## Run from source

Install Python 3.12 or newer, then from this folder:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python launcher.py
```

Yggdrasil starts a local-only web server and opens the site in your default
browser, and prints the main page URL. Only one launcher instance runs at a
time; a second launch prints the URL of the running instance when available,
without opening another browser window. Its data is kept in
`%LOCALAPPDATA%\Yggdrasil` on Windows. Set `YGGDRASIL_DATA_DIR` to use a
different local folder (useful for testing or moving the data folder).

## Windows installer

Build the installer on Windows with Python and Inno Setup 6 installed:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
.\packaging\build_windows.ps1
```

The script bundles the Python app and assets, then compiles the installer. It
creates Start Menu and desktop shortcuts. Uninstalling does not delete family
data.

## Development

```sh
python -m pip install -r requirements-dev.txt
python -m pytest
```

The app binds only to `127.0.0.1`; it is not a network-hosted service. Keep
regular backups of family data, especially before importing a large GEDCOM.
