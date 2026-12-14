// entrypoint for login.html
import './../../css/base/reset.css';
// tokens.css y themes.css vienen por <link> desde public/css/base/
// (fuera del bundle, para que el minificador no dropee sus :root).
import './../../css/base/themes-professional.css';
import './../../css/components/auth.css';
import './../../css/components/toast.css';

import { initLoginPage } from '../features/auth/login';
import '../features/ui/toast';

initLoginPage();
