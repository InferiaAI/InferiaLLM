import colors from "tailwindcss/colors";
import animate from "tailwindcss-animate";

// Keep installed extensions and older utility names on the same neutral scale.
const scales = Object.fromEntries(
    "slate gray zinc stone red orange amber yellow lime green emerald teal cyan sky blue indigo violet purple fuchsia pink rose"
        .split(" ").map(name => [name, colors.neutral]),
);

/** @type {import('tailwindcss').Config} */
export default {
    darkMode: "class",
    content: [
        "./pages/**/*.{ts,tsx}",
        "./components/**/*.{ts,tsx}",
        "./app/**/*.{ts,tsx}",
        "./src/**/*.{ts,tsx}",
    ],
    theme: {
        borderRadius: Object.fromEntries(
            ["none", "sm", "DEFAULT", "md", "lg", "xl", "2xl", "3xl", "full"].map(size => [size, "0px"]),
        ),
        container: {
            center: true,
            padding: "2rem",
            screens: {
                "2xl": "1400px",
            },
        },
        extend: {
            colors: {
                border: "hsl(var(--border))",
                input: "hsl(var(--input))",
                ring: "hsl(var(--ring))",
                background: "hsl(var(--background))",
                foreground: "hsl(var(--foreground))",
                sidebar: "hsl(var(--sidebar))",
                ...scales,
                cream: { DEFAULT: "#ffffff", deep: "#f5f5f5" },
                ember: { ...colors.neutral, 500: "#424242", 600: "#181818", 700: "#000000" },
                fg: {
                    DEFAULT: "hsl(var(--foreground))",
                    secondary: "hsl(var(--secondary-foreground))",
                    muted: "hsl(var(--muted-foreground))",
                },
                primary: {
                    DEFAULT: "hsl(var(--primary))",
                    foreground: "hsl(var(--primary-foreground))",
                },
                secondary: {
                    DEFAULT: "hsl(var(--secondary))",
                    foreground: "hsl(var(--secondary-foreground))",
                },
                destructive: {
                    DEFAULT: "hsl(var(--destructive))",
                    foreground: "hsl(var(--destructive-foreground))",
                },
                muted: {
                    DEFAULT: "hsl(var(--muted))",
                    foreground: "hsl(var(--muted-foreground))",
                },
                accent: {
                    DEFAULT: "hsl(var(--accent))",
                    foreground: "hsl(var(--accent-foreground))",
                },
                popover: {
                    DEFAULT: "hsl(var(--popover))",
                    foreground: "hsl(var(--popover-foreground))",
                },
                card: {
                    DEFAULT: "hsl(var(--card))",
                    foreground: "hsl(var(--card-foreground))",
                },
            },
            fontFamily: {
                sans: ["Helvetica Neue", "Segoe UI", "Liberation Sans", "sans-serif"],
                serif: ["'DM Serif Display'", "Georgia", "serif"],
                mono: ["SFMono-Regular", "Consolas", "Liberation Mono", "monospace"],
            },
        },
    },
    plugins: [animate],
}
