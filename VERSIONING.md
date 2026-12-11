# Versioning Policy

The Datamoll Provider SDK for Python follows Semantic Versioning independently
from Core Engine deploy versions.

## Version Format

Versions use `MAJOR.MINOR.PATCH`:

- `PATCH` for backwards-compatible bug fixes, packaging fixes, test updates,
  and documentation corrections.
- `MINOR` for backwards-compatible features, new helper methods, new typed
  models, new optional behavior, and beta API changes before `1.0.0`.
- `MAJOR` for breaking changes after `1.0.0`.

Before `1.0.0`, the SDK is considered beta. Breaking changes are allowed only
in `MINOR` releases and must be documented in `CHANGELOG.md`.

## Compatibility Commitments

The SDK must keep these guarantees for partner backends:

- Credentials remain backend-only and are never accepted in browser-oriented
  flows.
- Public methods call only the documented Datamoll External Provider API.
- `create_order_with_recovery()` keeps stable idempotency behavior around
  `external_order_id`.
- Typed errors preserve `request_id` when the API or SDK has one.
- Patch releases must not change method names, required arguments, response
  wrapper shape, or retry classification.

## Breaking Changes

These require a `MAJOR` release after `1.0.0`, or a clearly documented `MINOR`
release before `1.0.0`:

- Renaming or removing public methods.
- Changing required constructor arguments.
- Changing `DatamollApiResponse` or `DatamollApiError` public attributes.
- Changing checkout recovery/idempotency semantics.
- Removing supported Python versions.
- Making validation stricter in a way that can reject previously valid Provider
  API responses.

## Release Checklist

For every self-hosted release:

1. Update `pyproject.toml` and `datamoll_provider.__version__`.
2. Update `CHANGELOG.md`.
3. Regenerate OpenAPI-derived models if the public contract changed.
4. Run unit tests, compile checks, dependency audit, docs build, checksum
   verification, clean wheel install smoke test, and archive secret scan.
5. Run `python scripts/pack_release.py`.
6. Publish the generated wheel/sdist plus `.sha256` files and `manifest.json`
   through `docs.datamollcore.com/downloads`.
