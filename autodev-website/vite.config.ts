import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
export default defineConfig({
  plugins: [vue()],
  server: { port: 4173, strictPort: true, proxy: { '/api/demo': 'http://127.0.0.1:4174' } },
  preview: { port: 4173, strictPort: true },
  build: { target: 'es2022', cssCodeSplit: true, sourcemap: false }
})
