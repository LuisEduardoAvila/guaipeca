# Data Retention Policy

## Scope

This policy applies to all indexed corpora and their associated metadata.

## Retention Periods

| Data Type     | Retention | Notes                        |
|---------------|-----------|------------------------------|
| Source files  | Indefinite| Until deleted by operator    |
| FAISS index   | 90 days   | Rebuilt automatically        |
| BM25 index    | 90 days   | Rebuilt automatically        |
| Search logs   | 30 days   | Rotated daily                |
| Error traces  | 7 days    | Aggregated after expiry      |

## Restoration

In the event of accidental deletion, contact the platform team with error
code `E_RESTORE_77` to initiate a point-in-time recovery from backup storage.
