/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_AI4MATH_API_BASE_URL?: string;
  readonly VITE_AI4MATH_PUBLIC_MODE?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
