import { defineConfig } from 'vite';
import { resolve } from 'node:path';

export default defineConfig(({ command }) => ({
  root: resolve(__dirname),
  base: command === 'build' ? './' : '/',
  plugins: [
    {
      name: 'html-redirect',
      configureServer(server) {
        server.middlewares.use((req, _res, next) => {
          if (req.url === '/') {
            req.url = '/index.html';
          }
          next();
        });
      },
    },
    {
      // Minify HTML solo en build: fuera comentarios (4.1KB), indentación
      // inicial por línea y whitespace entre tags (9.7KB). Medido: -8.8% gzip
      // en index, -26% en login. Sin tocar contenido de <script>/<style>
      // (no hay bloques inline: todo va por atributos/src externos).
      name: 'html-minify-lite',
      apply: 'build',
      transformIndexHtml(html) {
        return html
          .replace(/<!--[\s\S]*?-->/g, '')
          .replace(/>\s+</g, '><')
          .replace(/^\s+/gm, '');
      },
    },
  ],
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // esbuild/minify por archivo DESCARTA las definiciones :root de
    // tokens.css/themes.css (--text-*, --canvas-*, --sans...) porque "no se
    // usan en el mismo archivo" — el CSS del build quedaba con todos los
    // var(--text-*) pero SIN definiciones (escala rota solo en dist).
    // Solución: esos dos archivos viven en public/css/base/ (copia verbatim,
    // fuera del bundle, enlazados por <link>) y el resto del CSS sí se
    // minifica. El script build corre un gate con grep que falla si alguna
    // definición clave desaparece del output (ver package.json).
    cssMinify: true,
    target: 'es2022',
    sourcemap: false, // FIX B8: antes `true` → exponía 1.7MB de source map en
                      // producción. Cambiado a false. Si se necesitan para
                      // debugging, correr con `vite build --mode development`.
    rollupOptions: {
      input: {
        main: resolve(__dirname, 'index.html'),
        login: resolve(__dirname, 'login.html'),
      },
    },
  },
  server: {
    host: '0.0.0.0',
    port: 5173,
    strictPort: false,
    proxy: (() => {
      const target = process.env.VITE_BACKEND_TARGET || 'http://127.0.0.1:8000';
      const wsTarget = target.replace(/^http/, 'ws');
      return {
        '/api': {
          target,
          ws: true,
          changeOrigin: true,
          secure: false,
          rewrite: (path: string) => path.replace(/^\/api/, ''),
        },
        '/auth': {
          target,
          changeOrigin: true,
          secure: false,
        },
        '/preview': {
          target,
          changeOrigin: true,
          secure: false,
        },
        '/jobs': {
          target,
          changeOrigin: true,
          secure: false,
        },
        '/projects': {
          target,
          changeOrigin: true,
          secure: false,
        },
        '/ws': {
          target: wsTarget,
          ws: true,
          changeOrigin: true,
          secure: false,
        },
      };
    })(),
  },
  resolve: {
    alias: {
      '@': resolve(__dirname, 'src'),
    },
  },
}));
