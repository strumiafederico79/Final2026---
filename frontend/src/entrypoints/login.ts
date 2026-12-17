// entrypoint for login.html
import './../../css/base/reset.css';
// tokens.css y themes.css vienen por <link> desde public/css/base/
// (fuera del bundle, para que el minificador no dropee sus :root).
import './../../css/base/themes-professional.css';
import './../../css/components/auth.css';
import './../../css/components/toast.css';

// BUGFIX: el switcher de temas solo se importaba desde entrypoints/index.ts —
// el tema persistido (localStorage) NUNCA se aplicaba en login.html: usuario
// con tema claro → login oscuro y consola clara (salto de materia). Importar
// el módulo aplica el tema guardado en el auto-boot, igual que en la consola.
import '../features/theme/switcher';
import { initLoginPage } from '../features/auth/login';
import '../features/ui/toast';

initLoginPage();
