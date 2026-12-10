import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Plain HTML/JS build in frontend/out, which the FastAPI server can host
  // (see Dockerfile). `npm run dev` is unaffected.
  output: "export",
};

export default nextConfig;
