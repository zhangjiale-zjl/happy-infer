rm -rf /var/log/memcache_hybrid/logs/*

source /usr/local/memfabric_hybrid/set_env.sh
source /usr/local/memcache_hybrid/set_env.sh
export MMC_META_CONFIG_PATH=/home/zjl/scripts/config/mmc-meta.conf
nohup /usr/local/memcache_hybrid/latest/aarch64-linux/bin/mmc_meta_service > mmc.log 2>&1  &
