export LD_LIBRARY_PATH=/usr/local/Ascend/ascend-toolkit/latest/python/site-packages/mooncake:$LD_LIBRARY_PATH

nohup mooncake_master \
	--enable_offload=true \
	--eviction_high_watermark_ratio 0.4 \
	--eviction_ratio 0.05 \
	--port 40096 \
	--metrics_port 9201 \
	> mc.log 2>&1 &
