# Runtime Profiles

`catalog.json` is the control-plane source for approved runtime tuples and
repository assignments. Astro CI uses the site's root `.node-version` and
`package.json#packageManager`. A consumer of the mise projection gate commits an
exact `mise.toml` and checksum-bearing `mise.lock`; the shared
`ci-runtime-profile` action proves those files are an exact projection of the
consumer's active assignment before installation.

The mise projection canary is `ForgingAlpha/alphaapps-site` on profile
`node-24-site`. Elixir repositories are intentionally not assigned until an
official mise release contains verified Linux Erlang prebuilt checksums. This
avoids publishing an approved profile that the current installer cannot enforce.

Profile-governed runtime updates change a complete compatible tuple here first. Direct consumer
runtime changes fail required CI. Generic Renovate mise updates and lock-file
maintenance remain disabled until the constrained projection writer is active.

Catalog source becomes active through its checked, human-reviewed merge into
protected `.github/main`. Each execution uses the catalog from its exact resolved
checking source; later main movement does not replace that input. Source adoption
does not create an assignment, update a consumer lock, qualify a runtime backend
or establish hosted enrollment. Recovery uses the same human-reviewed main PR
path and records the exact restored or changed assignments.
