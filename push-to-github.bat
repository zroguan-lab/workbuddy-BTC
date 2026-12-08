@echo off
chcp 65001 >nul
cd /d "%~dp0"

set REPO=https://github.com/zroguan-lab/workbuddy-BTC.git

echo ============================================
echo  推送本工作台到 %REPO%
echo ============================================
echo.

git rev-parse --git-dir >nul 2>&1
if errorlevel 1 (
  echo [X] 当前目录不是 git 仓库。
  echo     请把本脚本放在 btc-workbench 目录（与 README.md 同级）再运行。
  pause
  exit /b 1
)

echo [1/3] 检查网络是否可达 github.com ...
curl -s -o nul --max-time 6 https://github.com
if errorlevel 1 (
  echo     直连失败，尝试使用系统代理环境变量 ...
  if defined HTTPS_PROXY (
    echo     使用 HTTPS_PROXY=%HTTPS_PROXY%
    git config --local http.proxy %HTTPS_PROXY%
  ) else (
    echo     [!] 没有 HTTPS_PROXY。若浏览器能开 GitHub 而这里不行，
    echo         说明 git 没走浏览器代理，请先设置一个可用代理端口再重跑，例如：
    echo           set HTTPS_PROXY=http://127.0.0.1:7890
  )
)

echo [2/3] 绑定远端 ...
git remote remove origin >nul 2>&1
git remote add origin %REPO%
git branch -M main

echo [3/3] 推送 main 分支 ...
echo     首次推送会要求登录：
echo       用户名 = zroguan-lab
echo       密码   = Personal Access Token（不是账号密码）
echo     没有 Token 时先到 https://github.com/settings/tokens 生成，
echo     scope 勾选 repo。
echo.
git push -u origin main

if errorlevel 1 (
  echo.
  echo [X] 推送失败。对照排查：
  echo     1. 网络：浏览器能开 github.com 但这里不通 -- git 不走浏览器代理，需单独给 git 设代理
  echo        git config --local http.proxy http://127.0.0.1:你的代理端口
  echo     2. 认证：密码填了账号密码 -- GitHub 已禁用，必须用 Personal Access Token
  echo     3. 历史冲突：仓库已有内容 -- 先 git pull --rebase origin main 再推
  echo.
  pause
  exit /b 1
)

echo.
echo [OK] 推送完成：https://github.com/zroguan-lab/workbuddy-BTC
echo.
pause
