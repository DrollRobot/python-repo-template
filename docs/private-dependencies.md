# Private dependencies

A project can depend, through git, on private repos. CI and Dependabot need credentials to read
them. This page calls the private repo a **library**, and a project that depends on it a
**consumer**.

Each library has a GitHub App that can only read that library. Each consumer gets its own key for
the App, so you can cut off one consumer without touching the others. Dependabot cannot use an App
when it updates `uv.lock`, so it gets a fine-grained personal access token (PAT).

The consumer needs the `private_repo_deps` feature, which is on by default. Its workflows skip the
steps for private libraries until the setup below is done.

The library and the consumer can be in different accounts, personal or organization. Dependencies
must use `https://` addresses, not SSH ones.

## 1. In the library's repo: make a key

This needs an admin of the account that owns the library. From the library's checkout:

```bash
uv run scripts/github_settings.py share-library
```

- The first time, it registers the App. You click "Create" on one GitHub page and "Install" on a
  second one.
- Each time, it opens the App's page. Click "Generate a private key" there to download a `.pem`
  file for one consumer.
- The first time, it also asks you to delete the key GitHub made with the App, and shows its
  fingerprint. Nobody has that key. Generate the consumer's key first, because GitHub does not
  delete an App's only key.
- It ends with the command for step 2.

If the library is not made from this template, copy `scripts/github_settings.py` into it for this
step.

Send the `.pem` file and the command to the consumer's developer. The file is a secret: use a
password manager or another private channel.

## 2. In the consumer's repo: store the key

This needs an admin of the consumer's repo. From its checkout:

```bash
uv run scripts/github_settings.py add-library OWNER/LIBRARY --client-id ID --key-file PATH
```

For a library on ghe.com, write `<org>.ghe.com/OWNER/LIBRARY`.

- It stores the key and the client id in the repo, and offers to delete the `.pem` file.
- It opens GitHub's form for the PAT, filled in. Choose the library under "Only select
  repositories", create the PAT, and paste it at the prompt. The prompt does not show it.
- It prints the values for step 3.

### Who can create the PAT

The PAT must come from the library's owner, or from a member of the organization that owns it who
can read the library. An outside collaborator cannot create one. If you cannot, ask one of those
people for a PAT, and paste theirs. `share-library` prints the address of the filled-in form for
them.

An organization can require an owner to approve each PAT. Until then the PAT cannot read the
library. An organization can also block these PATs. Dependabot then cannot update the project's
Python dependencies.

One PAT covers every library in an account. For a second library in the same account, the person
who created the PAT adds that library to it on GitHub.

## 3. Fill in the workflows and Dependabot

```bash
git grep -n "FIXME private library"
```

- **Workflows:** each has one pair of steps for a library. Fill in the values `add-library`
  printed. For each further library, copy the pair and give the copy its own `id`, such as
  `library-2`. Use the new id in the second step too. Spell `LIBRARY` as the dependency's address in
  `pyproject.toml`, capitals included. git treats two spellings as two addresses, and then does not
  use the token.
- **`.github/dependabot.yml`:** uncomment the `registries` block and both `registries: "*"` lines.
  Fill in the values `add-library` printed. Add one registry for each further account that owns a
  library.

## Replace a PAT

A PAT made with the filled-in form expires after 366 days. GitHub mails its creator before that.
Create a new one, or regenerate the old one, and store it in each consumer. `gh` asks for the
value:

```bash
gh secret set DEPENDABOT_PAT_OWNER --app dependabot
```

## Replace a consumer's key

Run steps 1 and 2 again. The new key takes the place of the old one in the consumer. Then delete
the old key, as below.

## Cut off a consumer

1. In the consumer, read the fingerprint of its key:

   ```bash
   gh variable get LIB_OWNER_LIBRARY_KEY_FINGERPRINT
   ```

2. On the App's page in the library's account, delete the key with that fingerprint.
3. Delete the PAT, or remove the library from it. Its creator does that on GitHub. An organization
   owner can also revoke it.

An App can have 25 keys, so a library can have 25 consumers with a key each.

## Remove a library from a consumer

1. Remove its steps from the workflows, and the dependency from `pyproject.toml`.
2. Delete what `add-library` stored:

   ```bash
   gh secret delete LIB_OWNER_LIBRARY_APP_KEY
   gh secret delete LIB_OWNER_LIBRARY_APP_KEY --app dependabot
   gh variable delete LIB_OWNER_LIBRARY_CLIENT_ID
   gh variable delete LIB_OWNER_LIBRARY_KEY_FINGERPRINT
   ```

3. If it was the last library of its account, delete the PAT's secret and its registry in
   `dependabot.yml`:

   ```bash
   gh secret delete DEPENDABOT_PAT_OWNER --app dependabot
   ```

4. Delete the consumer's key from the App, as above.

## Projects with the older steps

Older projects have one App for all their libraries, with the names `GH_APP_CLIENT_ID`,
`GH_APP_PRIVATE_KEY` and `DEPENDABOT_GIT_TOKEN`. Those steps still work when all the libraries are
in one account, and a sync conflict in them can be settled by keeping the project's side.

`image.yml` is the exception: its steps and the `Dockerfile` changed together. Take the template's
side there. Then either run `add-library` for each library, or fill in the new steps with the old
names.

## Not tested

These are written to work, but have not been tried on real repos:

- Every combination with ghe.com: the project there, the library there, or both. `add-library`
  warns about each.
- Dependabot with libraries in two accounts on the same host.
