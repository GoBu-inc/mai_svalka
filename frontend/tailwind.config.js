/** @type {import('tailwindcss').Config} */
export default {
  darkMode: ["class"],
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    extend: {
      colors: {
        // MAI Aerospace UI — базовые токены
        canvas: "#05080E",
        surface: "#0A111D",
        "surface-2": "#0F1929",
        "surface-hover": "#142238",
        line: "rgba(125, 164, 220, 0.16)",
        "line-strong": "rgba(125, 164, 220, 0.36)",
        ink: "#F1F5F9",
        "ink-muted": "#94A3B8",
        "ink-dim": "#64748B",
        // Живой светлый авиационный голубой акцент (Трек B.3)
        mai: "#0EA5E9",
        "mai-hover": "#38BDF8",
        cyan: "#38BDF8",
        ai: "#818CF8",
        "signal-red": "#FF4B55",
        "signal-emerald": "#34D399",
        "signal-amber": "#FBBF24",

        // Семантические токены shadcn/ui поверх тёмной палитры MAI Aerospace UI
        background: "hsl(var(--background))",
        foreground: "hsl(var(--foreground))",
        card: {
          DEFAULT: "hsl(var(--card))",
          foreground: "hsl(var(--card-foreground))",
        },
        popover: {
          DEFAULT: "hsl(var(--popover))",
          foreground: "hsl(var(--popover-foreground))",
        },
        primary: {
          DEFAULT: "hsl(var(--primary))",
          foreground: "hsl(var(--primary-foreground))",
        },
        secondary: {
          DEFAULT: "hsl(var(--secondary))",
          foreground: "hsl(var(--secondary-foreground))",
        },
        muted: {
          DEFAULT: "hsl(var(--muted))",
          foreground: "hsl(var(--muted-foreground))",
        },
        accent: {
          DEFAULT: "hsl(var(--accent))",
          foreground: "hsl(var(--accent-foreground))",
        },
        destructive: {
          DEFAULT: "hsl(var(--destructive))",
          foreground: "hsl(var(--destructive-foreground))",
        },
        border: "hsl(var(--border))",
        input: "hsl(var(--input))",
        ring: "hsl(var(--ring))",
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
        lg: "var(--radius)",
      },
    },
  },
  plugins: [],
};
