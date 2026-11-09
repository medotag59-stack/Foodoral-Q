/**
 * Semantic design tokens for the mobile app.
 *
 * These tokens mirror the naming conventions used in web artifacts (index.css)
 * so that multi-artifact projects share a cohesive visual identity.
 *
 * Replace the placeholder values below with values that match the project's
 * brand. If a sibling web artifact exists, read its index.css and convert the
 * HSL values to hex so both artifacts use the same palette.
 *
 * To add dark mode, add a `dark` key with the same token names.
 * The useColors() hook will automatically pick it up.
 */

const colors = {
  light: {
    // Legacy aliases (kept for backward compatibility)
    text: '#17231f',
    tint: '#1e7654',

    // Core surfaces
    background: '#f4f6f3',
    foreground: '#17231f',

    // Cards / elevated surfaces
    card: '#ffffff',
    cardForeground: '#17231f',

    // Primary action color (buttons, links, active states)
    primary: '#1e7654',
    primaryForeground: '#ffffff',

    // Secondary / less-emphasis interactive surfaces
    secondary: '#e7f1ec',
    secondaryForeground: '#0d2b24',

    // Muted / subdued elements (dividers, timestamps, placeholders)
    muted: '#e7ebe8',
    mutedForeground: '#718078',

    // Accent highlights (badges, selected items, focus rings)
    accent: '#f2b84b',
    accentForeground: '#0d2b24',

    // Destructive actions (delete, error states)
    destructive: '#c0392b',
    destructiveForeground: '#ffffff',

    // Borders and input outlines
    border: '#e7ebe8',
    input: '#e7ebe8',
  },

  radius: 14,
};

export default colors;
