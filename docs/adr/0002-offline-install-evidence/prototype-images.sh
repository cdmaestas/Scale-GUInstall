#!/usr/bin/env bash
# Build per-architecture images with "docker run --platform" + commit. The legacy
# "docker build --platform" silently produced arm64 images on this machine.
cd "$(dirname "$0")"; mkdir -p imglogs
mk() {  # tag arch base command
  local want=$2; [ $2 = amd64 ] && want=x86_64
  docker rm -f tmp-$1 >/dev/null 2>&1
  if docker run --platform linux/$2 --name tmp-$1 $3 sh -c "$4" >imglogs/$1.log 2>&1 \
     && docker commit tmp-$1 $1 >/dev/null && [ "$(docker run --rm $1 uname -m 2>/dev/null)" = $want ]
  then echo "built $1 ($want)"; else echo "FAILED $1"; fi
  docker rm -f tmp-$1 >/dev/null 2>&1
}
py='apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends python3'
for a in amd64 ppc64le s390x; do
  docker rmi p-el9-$a p-ub2404-$a v-ub2404-$a >/dev/null 2>&1
  mk p-el9-$a $a almalinux:9 'dnf install -y -q python3.11' &
  mk p-ub2404-$a $a ubuntu:24.04 "$py" &
done
wait
for a in amd64 ppc64le s390x; do
  mk v-ub2404-$a $a p-ub2404-$a "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends python3-venv" &
  mk c-ub2404-$a $a p-ub2404-$a "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends python3-flask python3-waitress" &
done
docker rmi p-el8-amd64 >/dev/null 2>&1
mk p-el8-amd64 amd64 almalinux:8 'dnf install -y -q python3.11' &
wait
