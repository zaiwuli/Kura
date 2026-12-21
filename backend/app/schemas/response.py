def success(data=None, message="操作成功"):
    return {
        "code": 0,
        "message": message,
        "data": data
    }


def error(message="error", code=1):
    return {
        "code": code,
        "message": message,
        "data": None
    }


def paginated(items, total, page, page_size, message="操作成功"):
    """标准分页成功响应：page/pageSize/total/items/hasMore。"""
    return success({
        'page': page,
        'pageSize': page_size,
        'total': total,
        'items': items,
        'hasMore': (page - 1) * page_size + len(items) < total,
    }, message=message)
