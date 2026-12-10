# Windows installation

1. Install and start Docker Desktop with the WSL 2 backend and Linux containers. [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/)
2. In PowerShell, go to the repository directory and run:

   ```powershell
   .\windows\install.ps1
   ```

3. Choose an **ADMIN** password when prompted. Docker downloads MedGemma 2, EmbeddingGemma 2, and ClamAV definitions on the first run. Open **http://localhost:3001** after startup.

The script uses the Windows network address for the QR code. To choose another address, set `$env:DARNAHI_LAN_IP` in your PowerShell session and rerun the installer. If Windows Firewall prompts about incoming connections, enable access on the private network you use for Darnahi.

For logs and Compose management, see the [Docker instructions](../docker/README.md).
