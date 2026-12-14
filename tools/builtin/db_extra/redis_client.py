import json
from typing import Optional

def redis_get(url: str, key: str) -> str:
    """从 Redis 获取指定键的值。
    
    Args:
        url: Redis 连接地址 (如 redis://localhost:6379/0)
        key: 键名
    """
    try:
        import redis
        r = redis.from_url(url, decode_responses=True)
        value = r.get(key)
        if value is None:
            return f"✅ 键 '{key}' 不存在或值为 None。"
        return f"✅ 获取成功:\n{value}"
    except ImportError:
        return "❌ 缺少 redis 库，请先运行 install_python_package('redis')。"
    except Exception as e:
        return f"❌ 连接或读取失败: {str(e)}"

def redis_set(url: str, key: str, value: str, expire: Optional[int] = None) -> str:
    """向 Redis 设置键值对。
    
    Args:
        url: Redis 连接地址
        key: 键名
        value: 值
        expire: 过期时间（秒），可选
    """
    try:
        import redis
        r = redis.from_url(url, decode_responses=True)
        r.set(key, value, ex=expire)
        msg = f"✅ 键 '{key}' 设置成功。"
        if expire:
            msg += f" (有效期: {expire}秒)"
        return msg
    except ImportError:
        return "❌ 缺少 redis 库，请先运行 install_python_package('redis')。"
    except Exception as e:
        return f"❌ 连接或写入失败: {str(e)}"