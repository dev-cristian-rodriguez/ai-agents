# Dejar un VPS Linux (Ubuntu) listo para trabajar

Lo que hicimos con el VPS `diego`, en orden. Va pensado para un VPS que te dan con acceso `root` y una contraseña.

> En la terminal: copiar es **Ctrl+Shift+C** y pegar es **Ctrl+Shift+V**. Las contraseñas no se ven mientras las
> escribes: es normal.

## 1. Actualizar el sistema (como root)
```bash
apt update && apt full-upgrade -y
apt install -y unattended-upgrades git rsync
dpkg-reconfigure -plow unattended-upgrades     # responde "Yes": instala solo los parches de seguridad
```

## 2. Crear tu usuario (como root)
```bash
adduser cristian            # pon una contraseña fuerte; en los demás campos solo presiona Enter
usermod -aG sudo cristian   # para que pueda administrar con sudo
```

## 3. Entrar con llave SSH en vez de contraseña (en tu PC)
```bash
ls ~/.ssh/id_ed25519.pub || ssh-keygen -t ed25519   # crea la llave si no existe (passphrase opcional)
ssh-copy-id cristian@IP_DEL_VPS                      # pide la contraseña de cristian por última vez
ssh cristian@IP_DEL_VPS                              # debe entrar sin pedir contraseña
sudo whoami                                          # debe responder: root
```
- La **llave privada** (`id_ed25519`) nunca sale de tu PC. La **pública** (`.pub`) es la que va al VPS.
- Si pierdes la llave o la passphrase: crea otra y vuelve a copiarla. Si ya no puedes entrar por SSH, usa la consola
  web del proveedor con la contraseña de `cristian`.
- Atajo opcional en tu PC, en `~/.ssh/config`:
  ```
  Host mivps
    HostName IP_DEL_VPS
    User cristian
  ```
  Así entras con `ssh mivps`.

## 4. Firewall y protección contra intentos de entrada
```bash
sudo ufw allow OpenSSH && sudo ufw enable && sudo ufw status
sudo apt install -y fail2ban
```

## 5. ⚠️ Root: no cambiar su contraseña si el VPS es compartido
- Si te dieron el VPS (por ejemplo, el líder), **no cambies la contraseña de root**: `sudo passwd root` la *reemplaza*
  y deja afuera a quien la usaba. Para volver a la original, corre `sudo passwd root` otra vez y escribe la clave original.
- **Bloquear el acceso de root y las contraseñas por SSH** es lo más seguro, pero hazlo solo si nadie más entra como root.
  Antes, pídele a quien lo use su llave pública:
  ```bash
  sudo tee /etc/ssh/sshd_config.d/10-seguridad.conf <<'EOF'
  PermitRootLogin no
  PasswordAuthentication no
  EOF
  sudo sshd -t && sudo systemctl reload ssh      # prueba en OTRA terminal que puedes entrar antes de cerrar esta
  ```
  Para deshacerlo: `sudo rm /etc/ssh/sshd_config.d/10-seguridad.conf && sudo systemctl reload ssh`.

## 6. Moverte entre usuarios
| Desde | Hacia | Comando |
| --- | --- | --- |
| root | cristian | `su - cristian` (no pide contraseña) |
| cristian | root | `sudo -i` (contraseña de cristian) o `su -` (contraseña de root) |
| cualquiera | volver | `exit` |

Cada usuario tiene su propia carpeta (`/root`, `/home/cristian`). Lo que instalas con `apt` sirve para todos; lo que
instalas dentro de la carpeta de un usuario solo lo ve ese usuario.

## 7. Instalar herramientas (Hermes, Claude…) en tu usuario, NO en root
Un agente de IA que corre como root puede hacer cualquier cosa en el servidor. Instálalo siempre como `cristian`:
```bash
curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash && source ~/.bashrc
sudo loginctl enable-linger cristian      # para que sus servicios sigan corriendo cuando cierras la sesión SSH
```

**Error típico: `Permission denied` dentro de tu propia carpeta.** Pasa cuando algo se creó con sudo o como root. Se
arregla devolviéndole la carpeta a tu usuario (como root):
```bash
chown -R cristian:cristian /home/cristian
```
Si una instalación quedó a medias, lo más limpio es borrarla y volver a instalar:
`rm -rf ~/.hermes ~/.local/bin/hermes`, después reinstalar.

## 8. Acceso a un repo privado desde el VPS (solo lectura)
```bash
ssh-keygen -t ed25519 -f ~/.ssh/mi-repo -N ""
cat ~/.ssh/mi-repo.pub     # pégala en GitHub: repo → Settings → Deploy keys (SIN "Allow write access")
printf 'Host github-mi-repo\n  HostName github.com\n  User git\n  IdentityFile ~/.ssh/mi-repo\n' >> ~/.ssh/config
git clone git@github-mi-repo:USUARIO/REPO.git ~/REPO
```

## 9. Pendiente: quitarle sudo al usuario que corre el agente
Lo ideal es que el usuario que corre Hermes **no tenga sudo**. Para administrar, usa `su -` con la contraseña de root.
Antes de quitarlo, confirma que sabes esa contraseña:
```bash
su -                      # prueba la contraseña de root
deluser cristian sudo     # dentro de root; aplica la próxima vez que entres
```
Mientras tenga sudo:
- nunca configures sudo sin contraseña (`NOPASSWD`);
- corre `sudo -k` antes de abrir `hermes`;
- deja los archivos de llaves y tokens con `chmod 600`;
- pon un tope de gasto en la consola del proveedor del modelo;
- no expongas puertos de Hermes a internet.
