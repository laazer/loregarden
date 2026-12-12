# Storage Provider Abstraction

## Context

Build a storage provider abstraction for TinkerCG's file storage needs (card art uploads, print-ready file storage). Wraps S3 or compatible object storage behind a clean interface.

## Scope

- Abstract storage interface (upload, download, delete, generate_presigned_url)
- S3 implementation for production
- Local filesystem implementation for development
- Storage paths: card art, preview images, print files
- Presigned URL generation for client-side uploads

## Acceptance Criteria

- AbstractStorageProvider with methods: upload, download, delete, get_url, generate_presigned_url
- S3StorageProvider implementing full interface
- LocalStorageProvider for development/testing
- Storage path convention: `tinkercg/{type}/{creator_id}/{card_id}/{filename}`
- Presigned URL generation for direct browser uploads
- Provider selection via Django settings
- File type validation (allowed extensions, max size)

## Agent Execution Prompt

You are implementing "Storage Provider Abstraction" for TinkerCG. Goal: create a storage abstraction for file operations. Interface: AbstractStorageProvider with methods: `upload(key, file_data, content_type) → url`, `download(key) → file_data`, `delete(key) → bool`, `get_url(key) → url`, `generate_presigned_url(key, content_type, expires_in) → presigned_url`. Implementations: (1) S3StorageProvider — uses boto3, bucket name from settings, region from settings; (2) LocalStorageProvider — stores files in `MEDIA_ROOT/tinkercg/`, serves via Django in development. Key convention: `tinkercg/art/{creator_id}/{card_id}/{filename}`, `tinkercg/previews/{card_id}/{size}.png`, `tinkercg/print/{batch_id}/{card_id}/{filename}`. File validation: allowed types (png, jpg, pdf), max size (50MB for art, 200MB for print files). Provider selection via `TINKERCG_STORAGE_BACKEND` setting. Check existing loremaker common utilities for any shared storage patterns. Place in `server/loremaker/common/storage/` if shared, or `server/loremaker/tinkercg_cards/storage/`.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- Loremaker common (shared utilities)

## Definition of Done

- Abstract interface defined
- S3 and local implementations functional
- Presigned URL generation working
- File validation enforced
- Provider configurable via settings
- Ticket moved to 02_complete.
