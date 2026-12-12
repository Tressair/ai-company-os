# AI Company OS recovery on another machine

1. Use a trusted recovery computer with Python 3.11 or newer and the Python `cryptography` package available. Retrieve this kit and an encrypted backup from the Tressair business Drive or from a separately stored copy. Keep the original encrypted filename intact.
2. Obtain the backup key from founder-controlled storage independent of the original PC, such as a password manager accessible from another device or a sealed offline copy. Ensure the password manager recovery method is also available independently. Keep the key separate from the kit and encrypted archives.
3. Open an interactive terminal on the recovery computer and run `python recover_encrypted_backup.py "<original .enc path>"`. Enter the independently held key only at the hidden prompt. Compare the printed ciphertext SHA-256 with a trusted record. The command authenticates the ciphertext and, for project ZIPs, verifies every member digest. It does not need the production checkout, production environment variables, or database access.
4. For extraction, use a fresh local directory outside cloud sync and add `--out "<new local ZIP or dump path>"`. Extract only into the recovery workspace. For Git, verify the extracted bundle, clone it into a new checkout, and apply reviewed worktree patches against their recorded base commits. For PostgreSQL, restore the dump to a disposable database first. Keep plaintext output out of synced folders and remove disposable plaintext after validation.
5. Record the archive filename, the ciphertext digest, and whether authentication succeeded using the independently retrieved key. Never record the key in this log.

Keep the list of known verified ciphertext digests (archive name and SHA-256) in a local log outside this
repository, for example next to the encrypted backups, and compare against it in step 3.
