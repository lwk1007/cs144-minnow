#include "reassembler.hh"
#include <algorithm>
#include <map>
#include <string>

using namespace std;

void Reassembler::insert( uint64_t first_index, string data, bool is_last_substring )
{
  // Step1: 记录流尾
  if ( is_last_substring ) {
    has_last_ = true;
    last_index_ = first_index + data.size();
  }

  // Step2: 左裁剪
  if ( first_index < next_index_ ) {
    uint64_t skip = next_index_ - first_index;
    if ( skip >= data.size() ) {
      data.clear();
    } else {
      data = data.substr( skip );
    }
    first_index = next_index_;
  }

  // Step3: 右裁剪（数据非空才做）
  if ( !data.empty() ) {
    uint64_t cap_end = next_index_ + output_.writer().available_capacity();
    if ( first_index >= cap_end ) {
      data.clear();
    } else if ( first_index + data.size() > cap_end ) {
      data = data.substr( 0, cap_end - first_index );
    }
  }

  // Step4: 归并插入（数据非空才做）
  if ( !data.empty() ) {
    uint64_t start = first_index;
    uint64_t end = start + data.size();

    auto it = pending_.upper_bound( start );
    if ( it != pending_.begin() ) {
      auto prev_it = prev( it );
      uint64_t prev_start = prev_it->first;
      uint64_t prev_end = prev_start + prev_it->second.size();
      if ( prev_end >= start ) {
        start = prev_start;
        string new_str = prev_it->second;
        if ( end > prev_end ) {
          new_str += data.substr( prev_end - first_index );
        }
        data.swap( new_str );
        end = start + data.size();
        pending_.erase( prev_it );
      }
    }

    it = pending_.lower_bound( start );
    while ( it != pending_.end() && it->first <= end ) {
      uint64_t seg_start = it->first;
      uint64_t seg_end = seg_start + it->second.size();
      if ( seg_end > end ) {
        data += it->second.substr( end - seg_start );
        end = seg_end;
      }
      it = pending_.erase( it );
    }
    pending_[start] = move( data );
  }

  // Step5: 交付
  while ( !pending_.empty() ) {
    auto front_it = pending_.begin();
    if ( front_it->first != next_index_ ) {
      break;
    }
    string deliver = move( front_it->second );
    pending_.erase( front_it );
    output_.writer().push( deliver );
    next_index_ += deliver.size();
  }

  // Step6: 关闭
  if ( has_last_ && next_index_ == last_index_ ) {
    output_.writer().close();
  }
}

uint64_t Reassembler::bytes_pending() const
{
  uint64_t total = 0;
  for ( const auto& entry : pending_ ) {
    total += entry.second.size();
  }
  return total;
}
