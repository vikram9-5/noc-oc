/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        // ── Brand: deep indigo, chosen over generic Tailwind "blue" so the
        // portal doesn't read as a default template. Used for nav-active
        // state, primary buttons, and chart accents.
        brand: {
          50:  '#eef1fd',
          100: '#dde3fb',
          400: '#5b64d9',
          500: '#3c3fc4',
          600: '#2e2fa0',
          700: '#252480',
        },
        // ── Surface: light NOC-console greys. Named "surface" (not
        // redefining Tailwind's own slate scale) so every component that
        // already references bg-surface-800 etc picks this up for free.
        surface: {
          900: '#f8f9fc',  // page background
          800: '#ffffff',  // card background
          700: '#eef0f6',  // subtle fills / hover
          600: '#dde1ea',  // borders
          500: '#c3c9d6',  // stronger borders / dividers
        },
        // ── Ink: dark navy used only for the sidebar + its header slice, to
        // match the reference "Monitoring Portal" mock -- everything else
        // (page content, cards) stays on the light "surface" scale above.
        ink: {
          // 50-500: neutral greys for content on light cards (were referenced
          // by Patch & Scripts / Remote Desktop but missing, so rendered unstyled)
          50:  '#f9fafb',
          100: '#f2f4f7',
          300: '#d0d5dd',
          500: '#667085',
          950: '#0a0f1e',
          900: '#0f1626',
          800: '#161e33',
          700: '#212a44',
          600: '#2c374f',
          400: '#8b93a7',
          200: '#c7cce0',
        },
        // ── Device-type accents for the Infrastructure Overview panel --
        // one distinct hue per category so the table/donut stay
        // scannable at a glance.
        sev: {
          disaster: '#b42318', high: '#e04f16', average: '#dc6803',
          warning: '#ca8504', info: '#1570ef', none: '#667085',
        },
        device: {
          server: '#3c3fc4',
          switch: '#0f9d8e',
          firewall: '#c2410c',
          router: '#7c3aed',
          loadbalancer: '#0891b2',
          storage: '#b45309',
          application: '#be185d',
          other: '#64748b',
        },
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', 'sans-serif'],
        mono: ['JetBrains Mono', 'monospace'],
      },
      animation: {
        'fade-in': 'fadeIn 0.3s ease-in-out',
        'slide-up': 'slideUp 0.3s ease-out',
        'pulse-slow': 'pulse 3s cubic-bezier(0.4, 0, 0.6, 1) infinite',
      },
      keyframes: {
        fadeIn: { '0%': { opacity: 0 }, '100%': { opacity: 1 } },
        slideUp: { '0%': { transform: 'translateY(12px)', opacity: 0 }, '100%': { transform: 'translateY(0)', opacity: 1 } },
      },
    },
  },
  plugins: [],
}
