# SEO Metadata, Open Graph Tags, Social Preview Cards

## Context

Implement SEO metadata and social sharing tags for all public TinkerCG pages built with muse. Ensures proper search engine indexing and attractive social media previews.

## Scope

- Page titles and meta descriptions for each public page
- Open Graph tags (og:title, og:description, og:image, og:url, og:type)
- Twitter Card tags (twitter:card, twitter:title, twitter:description, twitter:image)
- Structured data (JSON-LD) for product/service
- Sitemap.xml generation
- Robots.txt configuration
- Built using muse's SEO management features

## Acceptance Criteria

- Each public page has unique title tag and meta description
- Open Graph tags render correct previews on Facebook/LinkedIn
- Twitter Card tags render correct previews on Twitter/X
- Social preview images created for each page
- JSON-LD structured data for TinkerCG service
- sitemap.xml lists all public pages
- robots.txt allows search engine crawling of public pages
- SEO metadata manageable via muse's CMS

## Agent Execution Prompt

You are implementing "SEO Metadata, Open Graph Tags, Social Preview Cards" for TinkerCG using the muse sub-project. Goal: optimize all public pages for search and social sharing. Per page: (1) Title tag — unique, keyword-rich, < 60 chars (e.g., "TinkerCG - Custom Card Design & Batch Printing"); (2) Meta description — unique, compelling, < 155 chars; (3) Open Graph: og:title, og:description, og:image (1200x630px preview), og:url (canonical), og:type (website); (4) Twitter Card: twitter:card (summary_large_image), twitter:title, twitter:description, twitter:image. Global: (5) JSON-LD structured data (Organization, Product/Service schema); (6) sitemap.xml listing all public pages with lastmod dates; (7) robots.txt allowing public pages, blocking /api/, /admin/. Use muse's SEO features for metadata management. Create social preview images for each page (can be templated). Follow muse's SEO conventions.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- muse Sprint 10 (page builder with SEO management)

## Definition of Done

- All pages have unique titles and descriptions
- OG and Twitter tags rendering correct previews
- JSON-LD structured data present
- sitemap.xml and robots.txt configured
- Ticket moved to 02_complete.
