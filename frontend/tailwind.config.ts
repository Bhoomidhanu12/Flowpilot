import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#142e36",
        teal: "#087e79",
        canvas: "#f4f7f6",
      },
    },
  },
  plugins: [],
};

export default config;
