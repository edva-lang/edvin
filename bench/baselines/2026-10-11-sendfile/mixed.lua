local requests = {}
function init(args)
requests = {wrk.format("GET", "/plaintext"),wrk.format("GET", "/small.txt"),wrk.format("GET", "/medium.txt")}
end
local next_request = 0
function request()
  next_request = next_request % #requests + 1
  return requests[next_request]
end
