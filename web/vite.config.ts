import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// 端口固定 5173：后端 CORS 白名单写的是这个源（见 app/main.py）。
// 让 Vite 在端口被占时直接报错，而不是自动跳到 5174——跳了之后
// 每个请求都会变成跨域失败，现象是"接口全 404"，排查起来很绕。
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
  },
})
