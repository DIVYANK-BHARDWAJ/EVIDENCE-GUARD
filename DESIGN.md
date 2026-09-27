# Design System — Forensic War Room (Video Search MVP)

## Product Context
- **What this is:** A natural-language video retrieval system for recorded CCTV and bodycam footage.
- **Who it's for:** Security monitors, forensic investigators, law enforcement, and system admins.
- **Space/industry:** Security, surveillance, and forensic tech.
- **Project type:** Data-heavy internal tool / operational dashboard.

## Aesthetic Direction
- **Direction:** Industrial/Utilitarian (Dark Mode First). This is serious software for serious work. It should feel robust, data-dense, and highly functional.
- **Decoration level:** Minimal. No decorative gradients, no bouncy animations. Typography, grid lines, and video thumbnails do all the visual work.

## Core Principles
1. **Content over chrome:** Video footage and search results are the hero. The UI should recede into the background.
2. **Data density:** Operators need to see a lot of information (timestamps, camera IDs, confidence scores) without scrolling.
3. **High contrast:** Crucial for environments with low ambient light (security operations centers).
4. **Immediate feedback:** State changes (uploading, analyzing, searching) must be starkly visible.

## Typography
- **Display & UI (Sans-serif):** `Inter` or `Geist`. (Highly legible at small sizes, serious, unopinionated).
- **Data & Timecodes (Monospace):** `JetBrains Mono` or `Geist Mono`. (Essential for timestamps, camera IDs, and tabular data where alignment matters).

*Role Assignment:*
- Headings & Primary CTA: `Geist` (Semibold)
- Body text & secondary labels: `Geist` (Regular, 14px/13px for density)
- Metadata (Timestamps, Camera IDs, Confidence Scores): `Geist Mono` (Regular, 12px)

## Color Palette (Dark Theme)
This palette uses deep, cool grays to reduce eye strain, with a stark, high-visibility accent color.

- **Backgrounds:**
  - App Background: `#0A0A0A` (Near Black)
  - Surface/Panel: `#141414` (Deep Gray, for separating sections)
  - Surface Highlight: `#262626` (Hover states, borders)
- **Text:**
  - Primary text: `#F5F5F5` (Off-white)
  - Secondary/Muted text: `#A3A3A3` (Mid Gray)
- **Accents & Status:**
  - Primary Accent (Action/Active): `#34d399` (Tactical Green - conveys operation success / active tracking).
  - Warning/Alert: `#fbbf24` (Amber - for missing data or cautions).
  - Critical/Error: `#ef4444` (Red).

## Layout & Spacing
- **Approach:** Grid-disciplined dashboard.
- **Base Unit:** 4px (tight spacing for data density).
- **Paddings:** Panels use 16px/24px padding. Components inside panels use 8px/12px padding.
- **Borders:** Thin, solid `1px` borders (`#333333`) to delineate zones.
- **Border Radius:** `2px` or `4px` (Very sharp, industrial feel. No pill-shaped buttons).

## Motion & Transitions
- **Approach:** Minimal-functional.
- **Speed:** Fast (100ms - 150ms).
- **Usage:** Only for state changes (hovering a video, clicking a button, expanding a panel). No entrance animations or scroll reveals. The UI should snap to attention.

## Safe Choices vs. Creative Risks
**Safe Choices:**
- Dark mode default is standard for video/security applications.
- Monospace fonts for timestamps (expected by operators).

**Risks taken:**
- **Extreme Brutalism:** Eliminating rounded corners and relying entirely on thin borders and strict grids. It risks feeling a bit harsh, but it perfectly fits the "War Room" vibe.
- **Neon Tactical Green Accent:** Using a very bright, terminal-like green instead of a standard corporate blue to give it an operational, high-stakes feel.
