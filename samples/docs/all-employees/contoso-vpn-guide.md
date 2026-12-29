# Contoso VPN and remote access guide (sample)

Fictional sample document.

## Connecting

1. Make sure your laptop is company-managed. Personal devices can't use the VPN.
2. Open the VPN client and choose the gateway closest to you: Europe, Americas or Asia Pacific.
3. Sign in with your Contoso account and approve the authenticator prompt.

## Common problems

- **The client says "certificate expired".** Connect to the office network once so the laptop can
  renew its certificate, or open a ticket if you work fully remotely.
- **You're connected but internal sites don't load.** Disconnect, restart the VPN service and try
  another gateway. If that doesn't help, open a ticket and include the gateway name.
- **Video calls are slow.** Calls don't need the VPN; disconnect it during meetings.

## Using the VPN

- Email, Teams and the other Microsoft 365 apps work without the VPN. Only internal sites and file
  servers need it, and only that traffic goes through the tunnel.
- A VPN session ends after 12 hours. Reconnect to start a new one.
- The VPN client updates itself on Tuesdays. Restart your laptop if it asks you to.
- On public Wi-Fi, connect the VPN before you open internal sites.
- If the authenticator prompt doesn't arrive, open the app and pull down to refresh, or type the
  six-digit code instead.

## Who can use it

- Contractors need a request from their Contoso sponsor. Their access lasts 90 days at a time.
- Linux is supported only on the company-managed Ubuntu image.

## Working abroad

Tell your manager before working from another country. Some countries block VPN traffic.
