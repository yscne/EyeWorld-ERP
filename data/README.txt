This folder holds the databases and the live configuration after install:

  optiflow_hq.db   HQ node database (created at first start)
  shop.db          Shop node database
  config.yaml      the live configuration (copied from the mode template
                   by install.py; editable here or in-app under
                   System -> Settings & Company — no restart needed)
  runtime-env.json written by install.py (mode, port, paths)

Back up this whole folder regularly — System -> Backup & Restore in the
app produces portable JSON port files with the same content.
