/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        canvas: "#05080E",
        surface: "#0A111D",
        "surface-2": "#0F1929",
        "surface-hover": "#142238",
        line: "rgba(125, 164, 220, 0.16)",
        "line-strong": "rgba(125, 164, 220, 0.36)",
        ink: "#F1F5F9",
        "ink-muted": "#94A3B8",
        "ink-dim": "#64748B",
        mai: "#075CFF",
        "mai-hover": "#256EFF",
        cyan: "#38BDF8",
        ai: "#818CF8",
        "signal-red": "#FF4B55",
        "signal-emerald": "#34D399",
        "signal-amber": "#FBBF24",
      },
      fontFamily: {
        sans: ["Manrope", "system-ui", "sans-serif"],
        // Manrope — кириллический fallback: в IBM Plex Mono нет глифа «№»
        // (символ рисовался tofu-боксом в бейджах «Институт №…»).
        mono: ["IBM Plex Mono", "Manrope", "monospace"],
      },
      borderRadius: {
        sm: "2px",
        DEFAULT: "3px",
        md: "4px",
      },
    },
  },
  plugins: [],
};
