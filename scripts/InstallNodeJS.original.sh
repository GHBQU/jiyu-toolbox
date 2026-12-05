#!/usr/bin/env bash
wget https://nodejs.org/dist/v26.13.0/node-v26.13.0-linux-arm64.tar.xz
tar -xJf node-v26.13.0-linux-arm64.tar.xz
sudo mv ./node-v26.13.0-linux-arm64  /usr/local/node
sudo ln -s /usr/local/node/bin/node /usr/bin/node
sudo ln -s /usr/local/node/bin/npm /usr/bin/npm
sudo ln -s /usr/local/node/bin/npx /usr/bin/npx
echo 'export PATH=/usr/local/node/bin:$PATH' >> ~/.bashrc
source ~/.bashrc
node -v
npm -v
