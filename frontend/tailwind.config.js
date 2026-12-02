/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  darkMode: 'class',
  theme: {
    extend: {
      fontFamily: {
        display: ['Raleway', 'Inter', 'system-ui', 'sans-serif'],
        sans: ['Inter', 'system-ui', '-apple-system', 'sans-serif'],
        mono: ['JetBrains Mono', 'Fira Code', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
      colors: {
        terminal: {
          bg: '#0e0d12',
          sidebar: '#131218',
          panel: '#181620',
          panelHover: '#1f1d29',
          panelBorder: 'rgba(255, 255, 255, 0.08)',
          borderStrong: 'rgba(255, 255, 255, 0.14)',
          card: '#14131b',
          cardBorder: 'rgba(255, 255, 255, 0.08)',
          accent: '#9013fe',
          accentHover: '#7c0fd8',
          accentLight: '#c084fc',
          accentSoft: '#d8b4fe',
          accentMuted: 'rgba(144, 19, 254, 0.14)',
          textMuted: '#9ca3af',
          bullish: '#10B981',
          bearish: '#F43F5E',
        },
      },
      boxShadow: {
        'violet-glow': '0 0 28px -8px rgba(144, 19, 254, 0.55)',
        'panel': '0 8px 30px -12px rgba(0, 0, 0, 0.65)',
      },
    },
  },
  plugins: [],
};
