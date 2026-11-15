# Receipt OCR — Future Feature Assessment

## Status

Not implemented. This document captures the design considerations so the
feature can be picked up deliberately rather than rediscovered.

## Summary

Receipt OCR would let users photograph a paper receipt and have the app
extract the merchant, date, and amount to prefill a transaction — reducing
manual entry to a single confirmation tap.

## Provider Options

| Provider | Approach | Accuracy | Cost per scan | Notes |
|---|---|---|---|---|
| Google Cloud Vision | `TEXT_DETECTION` on receipt image | High for printed receipts | ~$1.50 / 1000 pages | Requires GCP account, API key |
| AWS Textract | `AnalyzeExpense` (purpose-built for receipts) | Highest — structured line items | ~$50 / 1000 pages | Purpose-built but expensive |
| Groq / LLM vision | Send image to a multimodal LLM | Variable — depends on prompt | ~$0.01–0.05 / scan | Uses existing Groq relationship but needs a vision model |
| On-device (ML Kit) | Google ML Kit Text Recognition | Moderate — struggles with crumpled receipts | Free | Android-only, no server round trip, privacy-preserving |

## Privacy Requirements

- The app's privacy policy states that data shared with external services is
  limited to what is necessary. Receipt images contain personal information
  (merchant names, locations, purchase patterns).
- **On-device OCR** (ML Kit) is the most privacy-preserving option: no image
  leaves the device. Only the extracted text fields are sent to the backend.
- **Cloud OCR** (Google Vision, Textract) requires updating the privacy
  policy to disclose that receipt images are processed by a third-party
  provider.
- The user must be shown what was extracted and given the opportunity to
  correct or reject it before the transaction is saved. Silent auto-save is
  not acceptable for financial data.

## Extraction Accuracy

- Printed receipts from major Indonesian merchants (Indomaret, Alfamart,
  Grab, Gojek) will have the highest accuracy.
- Handwritten receipts, faded thermal paper, and crumpled receipts will
  require manual correction.
- The merchant-engine learning system (`src/utils/merchant-engine.ts`) should
  be used to match the extracted merchant name against learned categories.

## User Confirmation Flow

1. User photographs or selects a receipt image.
2. OCR extracts merchant, date, amount, and (optionally) line items.
3. The app shows a prefilled transaction form with the extracted fields
   highlighted for review.
4. User confirms or corrects the fields.
5. Transaction is saved with the receipt image attached (using the existing
   GridFS receipt attachment system).

## Recommendation

Start with **on-device ML Kit** for Android (free, privacy-preserving, no
provider cost) and evaluate accuracy against real Indonesian receipts. If
accuracy is insufficient for the target merchants, add **Google Cloud Vision**
as a cloud fallback with explicit privacy policy update and user consent.
