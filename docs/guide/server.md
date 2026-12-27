---
title: Server
description: Which OpenVFR server the Android and iOS app connects to, and how to switch in Settings.
sidebar:
  order: 17.3
---

The Android and iOS app talks to one OpenVFR server at a time — normally the
one it was built for. Settings → About → Server shows which one that is, and
lets you switch to another without installing a different build. The web app
does not need this: it is served by the server it belongs to.

## The choices

- **The app's own server** — the address the app was built for, shown on the
  Server row. This is where your account and synced routes normally live.
- **Staging** — a test server, in builds that have one. Its data can be test
  data: never use it for flight planning.
- **Custom server** — any OpenVFR server's address, typed here. Operators who
  run their own server (see the project's *self-hosting* guide) can point the
  app at it this way, without building a custom app.

## Typing a custom server

Enter the server's own address, for example `https://openvfr.example.org`.
Map and aviation data load from the same address, under `/tiles`.

- **Test connection** checks that the server answers before you save.
- The address must start with `https://`, except on your own machine or your
  local network, where `http://` is allowed (for trying out a server under
  development).
- **Only connect to servers you trust.** Your sign-in, routes, aircraft and
  flight logs are sent to whatever server you pick. A server run by someone
  else can read and change everything you sync to it.

## What happens when you switch

1. **You are signed out.** Accounts, and everything synced to them, are
   separate per server. Changes that have not been sent to the cloud yet
   are sent first, or you are asked before they are dropped.
2. **The app asks to be restarted.** The new server is used at the next
   start: close the app completely (swipe it away in the app switcher) and
   open it again. A strip at the top of every screen says so until then,
   and sign-in is blocked on the login screen for the same reason.
3. **Sign in again** on the new server — with an email code if you have no
   passkey there: passkeys are tied to the server's web address, so a
   passkey registered on the app's usual server does not work on another one.

Offline downloads you made from another server stay on the device, keyed to
the address they came from; the app fetches fresh from the new server.
