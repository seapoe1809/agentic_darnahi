#/* DARNA.HI
# * Copyright (c) 2023 Seapoe1809   <https://github.com/seapoe1809>
# * 
# * 
# *
# *   This program is free software: you can redistribute it and/or modify
# *   it under the terms of the GNU General Public License as published by
# *   the Free Software Foundation, either version 3 of the License, or
# *   (at your option) any later version.
# *
# *   This program is distributed in the hope that it will be useful,
# *   but WITHOUT ANY WARRANTY; without even the implied warranty of
# *   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# *   GNU General Public License for more details.
# *
# *   You should have received a copy of the GNU General Public License
# *   along with this program. If not, see <http://www.gnu.org/licenses/>.
# */
#will run to install the docker container and then replace the js module to allow opening port
import os
import subprocess
import shutil

MODULE = 'Weight_Tracker'
IMAGE = 'darnahi_weight_tracker'


def main():
    root = os.getcwd()
    directory = os.path.join(root, 'install_module', MODULE)
    subprocess.run(['docker', 'build', '-t', IMAGE, '.'], cwd=directory, check=True)
    subprocess.run([
        'docker', 'run', '-d', '--restart', 'unless-stopped', '--network', 'host',
        '--name', IMAGE, '-e', 'OLLAMA_HOST=http://localhost:11434', IMAGE,
    ], check=True)
    script = MODULE + '_script.js'
    shutil.copy(os.path.join(directory, script), os.path.join(root, 'static', script))


if __name__ == '__main__':
    main()
