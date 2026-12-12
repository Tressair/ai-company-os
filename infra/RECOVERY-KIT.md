# AI Company OS recovery on another machine

1. Use a trusted recovery computer with Python 3.11 or newer and the Python `cryptography` package available. Retrieve this kit and an encrypted backup from the Tressair business Drive or from a separately stored copy. Keep the original encrypted filename intact.
2. Obtain the backup key from founder-controlled storage independent of the original PC, such as a password manager accessible from another device or a sealed offline copy. Ensure the password manager recovery method is also available independently. Keep the key separate from the kit and encrypted archives.
3. Open an interactive terminal on the recovery computer and run `python recover_encrypted_backup.py "<original .enc path>"`. Enter the independently held key only at the hidden prompt. Compare the printed ciphertext SHA-256 with a trusted record. The command authenticates the ciphertext and, for project ZIPs, verifies every member digest. It does not need the production checkout, production environment variables, or database access.
4. For extraction, use a fresh local directory outside cloud sync and add `--out "<new local ZIP or dump path>"`. Extract only into the recovery workspace. For Git, verify the extracted bundle, clone it into a new checkout, and apply reviewed worktree patches against their recorded base commits. For PostgreSQL, restore the dump to a disposable database first. Keep plaintext output out of synced folders and remove disposable plaintext after validation.
5. Record the archive filename, the ciphertext digest, and whether authentication succeeded using the independently retrieved key. Never record the key in this log.

Known verified ciphertext digests from December 11, 2026:

| Archive | SHA-256 |
|---|---|
| `aico_2026-12-11_125949.dump.enc` | `121945180a387f778ad5d72f23a8b55ce5131cfe6d271c12281fdb3bc1770f53` |
| `aico-project-claude-20261211-171918-fba35439.zip.enc` | `74eae17b3035633258688c76bd09c6e2e50dec431fb4160e077ea5840b2a7000` |
