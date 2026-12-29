# Security policy

## Report a vulnerability

Report it privately: open the repository's **Security** tab and choose **Report a vulnerability**.
Don't open a public issue or pull request for a security problem.

Include what you found, how to reproduce it and the commit you tested. Leave out real tokens,
tenant or subscription IDs and personal data; describe them with placeholders.

## Scope

This is sample code that accompanies a book. Only the `main` branch gets fixes, and there is no
guaranteed response time.

## If you deploy it

- The Zammad API token can act as any Zammad user. Store it only as a GitHub environment secret,
  and rotate it if it may have been exposed.
- Keep key-based access disabled and don't add people to roles beyond the ones the templates assign.
- Anyone with a Foundry role that can read project connections can read the ticket guard's token.
  The guard also requires a proof of the signed-in user, so the token alone opens no tickets.
