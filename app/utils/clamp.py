
def clamp(value, min_value, max_value):
  if value is None:
    return min_value
  
  if value < min_value:
    return min_value


  return min(value, max_value)