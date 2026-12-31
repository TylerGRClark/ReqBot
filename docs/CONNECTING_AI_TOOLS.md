# Connecting an AI tool (ChatGPT, Claude, Gemini, your own platform)

This lets an AI tool search your ReqBot library, read-only, and quote the requirements it finds with their sources. It is optional and off until you switch it on.

ReqBot itself gains **no accounts and no logins**. The sign-in is done by a sign-in service you already run or choose (Cloudflare Access, Okta, Microsoft Entra ID, Keycloak, ...). ReqBot ships a small front door that checks that service's signed token and lets through only safe, read-only questions.

```
AI tool --HTTPS--> your gateway or tunnel --> connect-front --> mcp (ReqBot's connector) --> your library
                                                    |
                                              connect-verify  (checks the signed token from your sign-in service)
```

| Piece | What it is | What it does |
|---|---|---|
| `mcp` | ReqBot's existing read-only connector (`reqbot mcp --http`) | Answers search, trace, compare and similar questions. Reachable only by `connect-front`. |
| `connect-verify` | A small checker | Confirms the AI tool's token came from your sign-in service and names a person you allow. |
| `connect-front` | nginx running as an ordinary user | Asks the checker about every request, lets through only the tools you list, caps request rate and reply size, and writes one log line per call (who, which tool, how big). |

## Before you start

1. **A sign-in service that issues signed tokens (RS256 JWTs) and publishes its keys.** Cloudflare Access, Okta, Entra ID and Keycloak all do. For the common AI tools to sign in without you pasting anything, the service must also offer the standard OAuth discovery and automatic app registration they use ("dynamic client registration"). Cloudflare Access with *Managed OAuth* does. Check yours; if it does not, some AI tools let you enter an OAuth client by hand instead.
2. **A way to publish the front door over HTTPS** if the AI tool is a hosted product (ChatGPT, Claude, Gemini call in from the internet): your gateway, reverse proxy or a Cloudflare tunnel. The front door listens only on this machine's loopback; you decide how it is published. If your AI platform runs inside your own network, publish nothing and point it at the front door.

## Turn it on

1. Add these to `.env` next to `docker-compose.yml`. The secret the front door and the connector share is made for your install on the first start; there is nothing to create.

   ```ini
   CONNECT_JWKS_URL=<where your sign-in service publishes its keys>
   CONNECT_ISSUER=<the issuer its tokens carry>
   CONNECT_AUDIENCE=<the audience its tokens carry>
   # Optional:
   CONNECT_TOKEN_HEADER=Authorization        # the header carrying the token (default)
   CONNECT_IDENTITY_CLAIM=email              # the claim naming the person (default); use "sub" if there is no email in the token
   CONNECT_ALLOWED=@yourcompany.com          # people or @domains allowed; empty = anyone your sign-in service lets through
   CONNECT_PUBLIC_URL=                       # your published address without /mcp, e.g. https://reqbot.yourcompany.com. Turns on the sign-in signpost (below). Leave empty behind Cloudflare Access.
   CONNECT_CLIENT_IP_HEADER=                 # behind a tunnel or gateway: the header it puts the caller's address in (Cloudflare: CF-Connecting-IP). Used for the request limit and the log.
   CONNECT_LOG=                              # empty = shown by `logs connect-front`
   CONNECT_SCOPES=                           # scopes AI tools should ask your sign-in service for, separated by spaces (Keycloak: email)
   REQBOT_CONNECT_PORT=8780                  # where the front door listens on this machine (loopback only)
   REQBOT_CONNECT_TOOLS=get_status,list_documents,search_requirements,trace_requirement,compare_documents,map_evidence
   ```

2. Start it:

   ```bash
   sudo podman compose --profile connect up -d
   ```

The AI tool's address is then `https://<your published host>/mcp`.

### The sign-in signpost

An AI tool that gets "401" from your address needs to be told where to sign in. The MCP standard does this with a small public file on the connector's own address (OAuth protected resource metadata, RFC 9728). Cloudflare Access with Managed OAuth provides it for you. With any other sign-in service in front, set `CONNECT_PUBLIC_URL` and the front door provides it, naming `CONNECT_ISSUER` as the place to sign in.

### Keycloak

Tested with Keycloak 26.8 and the official MCP Python client on one private network over plain HTTP, not with Claude, ChatGPT or Gemini. The administrator-made client with its own mapper was checked on 26.8.4. In your realm:

1. Set `CONNECT_SCOPES=email`. Without named scopes a client asks for every scope Keycloak has and is refused (`invalid_scope`).
2. Turn on *Verify email* for the realm (or leave user self-registration off and set the addresses yourself). Unverified addresses are refused.
3. Give each AI tool a client entry that carries your audience (`CONNECT_AUDIENCE`). The audience is what says "this token is for ReqBot", so hand it only to apps meant to reach ReqBot. Either way:
   - **An administrator creates the client (recommended).** Public client, standard flow, PKCE S256, the tool's redirect address; the user types the client ID into the tool. Under the client's own *dedicated scope*, add an *Audience* mapper (included custom audience = your `CONNECT_AUDIENCE`, added to the access token). No other Keycloak rule changes, and no other app gets the audience.
   - **The tool registers itself.** The new client cannot be given a mapper in advance, so the *Audience* mapper has to sit in a client scope that is a **default of the whole realm**, which gives the audience to every app in that realm: use a realm kept for ReqBot alone. Keycloak also refuses self-registration by default (the anonymous *Trusted Hosts* client registration policy): allow the hosts your tools use. The test removed the policy, which lets anyone who can reach Keycloak register an app: do not do that on an exposed server.

### Sign-in service settings

| Service | `CONNECT_JWKS_URL` | `CONNECT_ISSUER` | `CONNECT_AUDIENCE` | `CONNECT_TOKEN_HEADER` |
|---|---|---|---|---|
| **Cloudflare Access** (self-hosted application, Managed OAuth on) | `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs` | `https://<team>.cloudflareaccess.com` | the application's *Application Audience (AUD) tag* | `Cf-Access-Jwt-Assertion` |
| **Okta** | the authorization server's `/v1/keys` | the authorization server's issuer URL | the audience you set on it | `Authorization` |
| **Microsoft Entra ID / Keycloak / others** | its `jwks_uri` (from its `/.well-known/openid-configuration`) | its `issuer` | the app's audience | `Authorization` |

Only RS256 tokens are accepted, and a token must carry an expiry, the right issuer and the right audience, and name a person (the identity claim). When that claim is `email`, a token saying `email_verified` is false is refused; a token that says nothing about it is accepted, so make sure your service only hands out addresses it has checked. Tokens for machines or services with no person in them are refused.

**Cloudflare Access notes (what we found testing with Claude, ChatGPT and Gemini, December 2026).** Turn on *Managed OAuth* for the application (Advanced settings) and allow dynamic client registration with these redirect addresses, because Cloudflare refuses a registration if any one address is missing: `https://claude.ai/*`, `https://claude.com/*`, `https://chatgpt.com/*`, `https://oauth-redirect.googleusercontent.com/*`, `https://oauth-redirect-sandbox.googleusercontent.com/*`, `https://oauth-redirect-test.googleusercontent.com/*`. A change to that list can take a minute to take effect. Apps change; if one is refused, its sign-in error names the address it tried.

## What it protects, and what it does not

- Only people your sign-in service lets through, and (if you set `CONNECT_ALLOWED`) only the people or domains you list, can ask anything. No token, an expired or forged token, or the wrong audience gets nothing.
- Only the tools you list can be called, and the tool list a client is shown matches. The default leaves out `generate_checklist`, whose replies are large; add it to `REQBOT_CONNECT_TOOLS` if you want it.
- Every tool is read-only: nothing can add, change or delete a document, start a job or read a setting.
- Requests are limited to 120 a minute per caller address with a burst of 40, a request body to 64 KB, and a reply to 12 MB (a bigger reply becomes a readable `REPLY_TOO_LARGE` error that tells the assistant to ask for less, never a cut-off answer; the limit is `MAX_REPLY` in `gate.js`, kept below `subrequest_output_buffer_size` in the nginx template).
- The connector can only read: it gets a database key that cannot change anything and a read-only view of the records, and writes only its own call log (`sudo podman compose exec mcp cat /root/mcp-log/requests.jsonl`). If you point it at your own database (`REQBOT_QDRANT_URL`), give the `mcp` service a read-only key of that database.
- It does **not** give different people different documents. Everyone who gets in sees the whole library. It does not encrypt traffic (your gateway or tunnel does that) and it is not a substitute for your own network team's review.
- The log (`sudo podman compose logs connect-front`) shows the person, the tool name, sizes and timing. It never holds a token or the question text.

## Check that it works

With a valid token from your sign-in service in `$TOKEN` and the front door on its default port:

```bash
# should print 401: no token
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8780/mcp -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"ping"}'
# should print 200
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8780/mcp -H 'Content-Type: application/json' -H "Authorization: Bearer $TOKEN" -d '{"jsonrpc":"2.0","id":1,"method":"ping"}'
```

Then add `https://<your host>/mcp` as a custom connector in the AI tool, sign in, and ask it a question about your library.

## Setting it up in each AI tool

Tested December 2026 with a Cloudflare Access sign-in (Managed OAuth) in front of the bundle. Menu names change often; if yours differ, look for "custom connector", "custom app" or "MCP server". In every case the address is `https://<your published host>/mcp`, and you sign in once through your own sign-in service in a browser window the tool opens.

| Tool | Result in testing | Plan used |
|---|---|---|
| Claude (custom connector) | Passed: sign-in, tool list, searches | Personal paid plan |
| ChatGPT (custom MCP connector) | Passed: sign-in, tool list, searches | Plus |
| Gemini (custom app) | Passed: sign-in, tool list, searches | Paid personal plan |

**Claude.** Settings, Connectors, add a custom connector. Give it a name and the address. Leave the client ID and secret empty (the tool registers itself). Sign in when prompted. Start a new chat, switch the connector on for it, and ask a question about your library.

**ChatGPT.** Settings, Apps (it may still say Connectors), Advanced settings; on some plans a *Developer mode* switch must be on before "create" appears. Create a custom MCP connector with the address. Authentication: **OAuth**. In the advanced options choose **Dynamic client registration** and the default scopes; leave the endpoint fields as ChatGPT fills them in. Sign in when prompted. In a new chat, enable the connector and ask for ReqBot by name ("Use the ReqBot tools to ..."). If the connector connects but shows no tools, remove it and add it again; ChatGPT remembers a failed first attempt.

**Gemini.** In the Gemini web app (not the phone app), Settings, Connected apps, add a custom app with the address. Your account must be 18 or older, in the US, with Gemini history turned on. Leave any client ID or secret fields empty. If it asks for them anyway, your sign-in service refused Google's registration: add Google's redirect addresses (see the Cloudflare notes above) and try again. Sign in when prompted, enable the app in a chat, and ask your question.

What a healthy connection looks like in the front door's log (`sudo podman compose logs connect-front`): a "method not found" for `server/discover`, then `initialize`, `tools/list`, and then your tool calls by name, each with the signed-in person. Gemini also tries a GET request for an optional stream; the front door answers 405, which is allowed and harmless.

## Troubleshooting

- **The AI tool says it connected but shows no tools.** Remove the connector and add it again. Some tools remember a failed first attempt and need a fresh start.
- **401 for everyone.** Check the audience and issuer match your sign-in service exactly (`sudo podman compose logs connect-verify` says why a token was refused, never the token). Make sure the sign-in service sends the token in the header you named.
- **The AI tool cannot register itself.** Your sign-in service may not offer automatic client registration, or does not list the tool's redirect address. See the Cloudflare notes above.
- **Why unknown requests get "method not found" and not "forbidden".** AI tools first try newer-protocol calls; the standard answer ("method not found") tells them to fall back. A plain "forbidden" makes some of them give up. The front door answers the standard way on purpose; keep that if you replace it with your own gateway.
- **Searches are slow.** The first search after a quiet period loads the models. See [Deployment](DEPLOYMENT.md) for the re-ranker and its CPU fallback.

## Turn it off

```bash
sudo podman compose --profile connect down
```

The library, the sign-in service and everything else are untouched.
